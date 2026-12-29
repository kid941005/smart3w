"""显式 live 基准的单元/集成测试：全部 mock 或使用禁用套件的 manifest，不触网。"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_benchmark as benchmark  # noqa: E402
import smart3w_live_benchmark as live  # noqa: E402


def _raw_manifest() -> dict[str, Any]:
    return json.loads(live.DEFAULT_LIVE_MANIFEST.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _write_manifest(tmp_path: Path, payload: object) -> Path:
    return _write_json(tmp_path / "live_manifest.json", payload)


def _disabled_manifest(tmp_path: Path) -> Path:
    return _write_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "name": "disabled-test",
            "description": "no suites, no network",
            "search": {"enabled": False},
            "fetch": {"enabled": False},
        },
    )


def _search_manifest(tmp_path: Path, rates: dict[str, float | None] | None = None) -> Path:
    return _write_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "name": "mock-search-live",
            "description": "mock providers, no network",
            "search": {
                "enabled": True,
                "k": 10,
                "language": "en",
                "providers": ["exa", "firecrawl"],
                "fusion_providers": ["exa", "firecrawl"],
                "fusion_mode": "balanced",
                "fusion_budget_seconds": 2,
                "pricing": {
                    "currency": "USD",
                    "tier": "anonymous_free",
                    "per_call": rates or {"exa": 0.01, "firecrawl": 0.02},
                },
                "queries": [
                    {
                        "id": "q-asyncio",
                        "query": "python asyncio documentation",
                        "intent": "official docs",
                        "expected_domains": ["docs.python.org"],
                        "qrels": {"https://docs.python.org/3/library/asyncio.html": 3},
                    }
                ],
            },
            "fetch": {"enabled": False},
        },
    )


def _public_content() -> str:
    return (
        "# Good\n\n"
        "Authorization: Bearer sk-supersecret123 token=fixturetoken999\n\n"
        "<script>alert('x')</script>\n\n"
        + "x" * 5000
        + "\n\nBODY_SENTINEL_UNIQUE"
    )


def _mock_fetch_execute(url: str, mode: str, timeout: float, retries: int) -> live.ModeExecution:
    if url == "https://example.com/":
        return live.ModeExecution(
            rc=0,
            content=_public_content(),
            elapsed_ms=12,
            method="python-http" if mode != "fetch" else "scrapling-http",
            http_status=200,
            content_type="text/html",
            final_url="https://example.com/",
            error="",
        )
    if url == "https://spa.example.org/app":
        if mode == "get":
            return live.ModeExecution(
                rc=0,
                content="# Shell\n\nLoading shell only",
                elapsed_ms=9,
                method="python-http",
                http_status=200,
                content_type="text/html",
                final_url=url,
                error="",
            )
        return live.ModeExecution(
            rc=0,
            content="# Rendered\n\nRendered app content",
            elapsed_ms=21,
            method="scrapling-http",
            http_status=200,
            content_type="text/html",
            final_url=url,
            error="",
        )
    if url == "https://httpbin.org/status/403":
        return live.ModeExecution(
            rc=1,
            content="",
            elapsed_ms=10,
            method=None,
            http_status=403,
            content_type="",
            final_url=url,
            error=(
                "HTTP 403 token=deniedsecret999 Authorization: Bearer sk-supersecret123"
            ),
        )
    raise AssertionError(f"unexpected fetch mock call: {url} {mode}")


# ---------------------------------------------------------------------------
# 离线安全、manifest 校验与公开 URL 约束
# ---------------------------------------------------------------------------


def test_default_manifest_is_valid_and_keyless_only() -> None:
    manifest = live.load_live_manifest()
    assert manifest["search"]["enabled"] is True
    assert manifest["fetch"]["enabled"] is True
    assert manifest["search"]["providers"] == [
        "tavily",
        "exa",
        "firecrawl",
        "anysearch",
    ]
    assert manifest["search"]["fusion_providers"] == ["exa", "firecrawl", "anysearch"]
    assert len(manifest["search"]["queries"]) == 4
    assert len(manifest["fetch"]["samples"]) == 8
    assert all(
        provider in live.KEYLESS_PROVIDERS
        for provider in manifest["search"]["providers"]
    )
    assert all(
        rate == 0.0 for rate in manifest["search"]["pricing"]["per_call"].values()
    )
    assert all(live.is_public_url(sample["url"]) for sample in manifest["fetch"]["samples"])
    assert all(
        set(sample["modes"]) <= {"get", "smart", "fetch"}
        for sample in manifest["fetch"]["samples"]
    )


def test_search_disabled_config_allows_empty_providers_and_queries(tmp_path: Path) -> None:
    path = _disabled_manifest(tmp_path)
    manifest = live.load_live_manifest(path)
    assert manifest["search"]["enabled"] is False
    assert manifest["search"]["providers"] == []
    assert manifest["fetch"]["enabled"] is False


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (
            lambda m: m["search"]["providers"].append("brave"),
            "匿名",
        ),
        (
            lambda m: m["search"]["fusion_providers"].append("tavily"),
            "上限",
        ),
        (
            lambda m: m["search"]["pricing"]["per_call"].__setitem__("exa", -0.1),
            "非负",
        ),
        (
            lambda m: m["search"]["pricing"]["per_call"].__setitem__("serpapi", 1.0),
            "未声明",
        ),
        (
            lambda m: m["search"]["queries"][0].__setitem__("qrels", {}),
            "qrels",
        ),
        (
            lambda m: m["fetch"]["samples"][0].__setitem__("url", "http://127.0.0.1/"),
            "公网",
        ),
        (
            lambda m: m["fetch"]["samples"][0].__setitem__("modes", ["stealthy"]),
            "只允许",
        ),
        (
            lambda m: m["fetch"]["samples"][0].__setitem__(
                "structure_expectations", {"not_a_metric": 1}
            ),
            "不支持",
        ),
        (
            lambda m: m["fetch"]["samples"][-1].__setitem__("public_fixture", True),
            "public_fixture",
        ),
    ],
)
def test_manifest_validation_rejects_unsafe_or_malformed_config(
    tmp_path: Path, mutate: Any, match: str
) -> None:
    payload = _raw_manifest()
    mutate(payload)
    path = _write_json(tmp_path / "bad.json", payload)
    with pytest.raises(ValueError, match=match):
        live.load_live_manifest(path)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/", True),
        ("https://docs.python.org/3/library/json.html", True),
        ("http://example.com/a?x=1", True),
        ("https://8.8.8.8/dns", True),
        ("https://localhost/", False),
        ("https://foo.localhost/", False),
        ("https://foo.internal/", False),
        ("https://127.0.0.1/", False),
        ("https://10.0.0.1/", False),
        ("https://192.168.1.10/", False),
        ("https://169.254.169.254/latest/meta-data", False),
        ("https://[::1]/", False),
        ("https://intranet/", False),
        ("https://user:pass@example.com/", False),
        ("ftp://example.com/file", False),
        ("file:///etc/passwd", False),
        ("https://example.com:99999/", False),
        ("", False),
        (None, False),
    ],
)
def test_is_public_url_rejects_local_private_reserved_and_userinfo(
    url: object, expected: bool
) -> None:
    assert live.is_public_url(url) is expected


def test_live_guard_requires_explicit_flag_before_any_manifest_or_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_manifest(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("manifest/network must not run without allow_live=True")

    monkeypatch.setattr(live, "load_live_manifest", fail_manifest)
    with pytest.raises(ValueError, match="显式启用"):
        live.run_live_benchmark()
    with pytest.raises(ValueError, match="显式启用"):
        live.run_live_benchmark(allow_live=1)  # type: ignore[arg-type]


def test_offline_run_never_calls_live_and_live_only_args_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_live(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("default offline path must not call live benchmark")

    monkeypatch.setattr(live, "run_live_benchmark", fail_live)
    report = benchmark.run_benchmark()
    assert report["benchmark"] == "smart3w-offline-quality-benchmark"
    assert report["offline"] is True
    assert report["network_used"] is False
    with pytest.raises(ValueError, match="仅在显式"):
        benchmark.run_benchmark(live_manifest="whatever.json")
    with pytest.raises(ValueError, match="仅在显式"):
        benchmark.run_benchmark(record_fixtures="whatever-dir")
    with pytest.raises(ValueError, match="冲突"):
        benchmark.run_benchmark(live=True, allow_live=False)
    with pytest.raises(ValueError, match="不支持同时使用"):
        benchmark.run_benchmark(live=True, suite="search")


def test_run_benchmark_live_flag_delegates_with_explicit_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_live(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"benchmark": live.LIVE_BENCHMARK_NAME, "mode": "live"}

    monkeypatch.setattr(live, "run_live_benchmark", fake_live)
    result = benchmark.run_benchmark(
        live=True, live_manifest="m.json", record_fixtures="fixtures-dir"
    )
    assert result["benchmark"] == live.LIVE_BENCHMARK_NAME
    assert captured == {
        "allow_live": True,
        "manifest_path": "m.json",
        "record_fixtures": "fixtures-dir",
    }
    captured.clear()
    benchmark.run_benchmark(allow_live=True)
    assert captured == {
        "allow_live": True,
        "manifest_path": None,
        "record_fixtures": None,
    }


# ---------------------------------------------------------------------------
# 脱敏、fixture 摘录、统计与成本
# ---------------------------------------------------------------------------


def test_redaction_covers_headers_tokens_keys_cookies_and_url_queries() -> None:
    raw = (
        "Authorization: Bearer sk-supersecret123\n"
        "Cookie: sessionid=abc123; csrftoken=zzz\n"
        "X-Api-Key: tvly-secret999\n"
        "api_key=hiddenvalue&token=tok123\n"
        "https://user:pass@example.com/path?api_key=querysecret&x=1\n"
        "https://api.example.com/v1?key=abc"
    )
    cleaned = live.redact_secrets(raw)
    for leaked in (
        "sk-supersecret123",
        "sessionid=abc123",
        "csrftoken=zzz",
        "tvly-secret999",
        "hiddenvalue",
        "tok123",
        "pass@",
        "querysecret",
        "key=abc",
    ):
        assert leaked not in cleaned
    assert "[REDACTED]" in cleaned
    assert "Cookie:" in cleaned
    assert "Authorization:" in cleaned


def test_sanitize_error_redacts_truncates_and_flattens_newlines() -> None:
    raw = "failure\nAuthorization: Bearer sk-supersecret123 " + "x" * 500
    cleaned = live.sanitize_error(raw)
    assert "sk-supersecret123" not in cleaned
    assert "\n" not in cleaned
    assert len(cleaned) <= 280
    assert cleaned.endswith("…")
    assert live.sanitize_error("") == ""
    assert live.sanitize_error(None) == ""


def test_fixture_excerpt_strips_script_redacts_secrets_and_truncates() -> None:
    raw = (
        "# Public Page\n\n"
        "<script>alert('x')</script>\n\n"
        "Authorization: Bearer sk-supersecret123 token=fixturetoken999\n\n"
        + "y" * 6000
    )
    excerpt = live.sanitize_fixture_excerpt(raw, limit=4000)
    assert len(excerpt) <= 4000
    assert excerpt.startswith("# Public Page")
    assert "<script>" not in excerpt
    assert "alert('x')" not in excerpt
    assert "sk-supersecret123" not in excerpt
    assert "fixturetoken999" not in excerpt
    assert "[REDACTED]" in excerpt


def test_cost_estimate_is_explicit_rates_times_calls_and_null_when_unknown() -> None:
    assert live._estimate_cost({"exa": 0.01, "firecrawl": 0.02}, {"exa": 2, "firecrawl": 1}) == pytest.approx(0.04)
    assert live._estimate_cost({"exa": 0.0}, {"exa": 3}) == 0.0
    assert live._estimate_cost({"exa": None}, {"exa": 1}) is None
    assert live._estimate_cost({"exa": None}, {"exa": 0}) == 0.0
    assert live._estimate_cost({}, {}) == 0.0
    assert live._estimate_cost({"exa": 0.01}, {"exa": 1, "firecrawl": 1}) is None


def test_latency_stats_percentiles_and_empty() -> None:
    stats = live._latency_stats([10, 20, 30, 40, 50, 60, 70, 80, 90, 100])
    assert stats == {
        "count": 10,
        "mean_ms": 55,
        "p50_ms": 50,
        "p95_ms": 100,
        "min_ms": 10,
        "max_ms": 100,
    }
    assert live._latency_stats([]) == {
        "count": 0,
        "mean_ms": None,
        "p50_ms": None,
        "p95_ms": None,
        "min_ms": None,
        "max_ms": None,
    }


def test_domain_matching_is_suffix_safe() -> None:
    assert live._domain_matches("https://www.docs.python.org/3/", ["docs.python.org"]) is True
    assert live._domain_matches("https://docs.python.org/3/", ["docs.python.org"]) is True
    assert live._domain_matches("https://evil-docs.python.org/", ["docs.python.org"]) is False
    assert live._domain_matches("https://evilpython.org/", ["python.org"]) is False


# ---------------------------------------------------------------------------
# 匿名搜索调用与搜索真值评估（mock）
# ---------------------------------------------------------------------------


def test_search_anonymous_calls_keyless_path_without_key_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    class FakeRow:
        def to_dict(self) -> dict[str, Any]:
            return {"url": "https://example.com/r", "provider": "exa", "title": "t"}

    class FakeProvider:
        keyless_capable = True

        def api_keys(self) -> list[str]:
            raise AssertionError("api_keys must not be consulted")

        def search(self, *args: Any, **kwargs: Any) -> list[FakeRow]:
            captured["args"] = args
            captured["kwargs"] = kwargs
            return [FakeRow()]

    monkeypatch.setitem(live.PROVIDERS, "exa", FakeProvider())
    rows = live._search_anonymous(
        "exa", "python asyncio documentation", count=4, language="en", intent="docs"
    )
    assert captured["kwargs"]["prefer_keyless"] is True
    assert captured["kwargs"]["intent"] == "docs"
    assert captured["args"][2:5] == (4, "en", "")
    assert rows[0]["access_mode"] == "anonymous"
    assert rows[0]["provider"] == "exa"
    with pytest.raises(ValueError, match="provider"):
        live._search_anonymous("not-a-provider", "q", count=1, language="en")


def test_run_live_search_measures_single_and_fusion_calls_costs_and_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relevant = "https://docs.python.org/3/library/asyncio.html"
    noise = "https://noise.example/blog?utm_source=x"
    calls: dict[str, int] = {}
    lock = threading.Lock()

    def fake_search(name: str, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        with lock:
            calls[name] = calls.get(name, 0) + 1
        if name == "exa":
            return [
                {"url": relevant, "title": "Python asyncio docs", "snippet": "official", "provider": "exa"},
                {"url": noise, "title": "Noise", "snippet": "noise", "provider": "exa"},
            ]
        if name == "firecrawl":
            return [
                {"url": noise, "title": "Noise", "snippet": "noise", "provider": "firecrawl"},
                {"url": relevant, "title": "Python asyncio docs", "snippet": "official", "provider": "firecrawl"},
            ]
        raise AssertionError(f"unexpected provider {name}")

    monkeypatch.setattr(live, "_search_anonymous", fake_search)
    report = live.run_live_benchmark(
        allow_live=True, manifest_path=_search_manifest(tmp_path)
    )
    assert report["benchmark"] == live.LIVE_BENCHMARK_NAME
    assert report["mode"] == "live"
    assert report["offline"] is False
    assert report["network_used"] is True
    assert report["suites_run"] == ["search"]
    assert report["fetch"] == {"enabled": False}
    search = report["search"]
    rows = {(row["mode"], row["query_id"]): row for row in search["queries"]}
    assert set(rows) == {
        ("exa", "q-asyncio"),
        ("firecrawl", "q-asyncio"),
        ("fusion", "q-asyncio"),
    }
    assert rows[("exa", "q-asyncio")]["ndcg_at_k"] == pytest.approx(1.0)
    assert rows[("firecrawl", "q-asyncio")]["ndcg_at_k"] == pytest.approx(0.6309)
    assert rows[("fusion", "q-asyncio")]["ndcg_at_k"] == pytest.approx(1.0)
    assert rows[("fusion", "q-asyncio")]["mrr"] == pytest.approx(1.0)
    assert rows[("fusion", "q-asyncio")]["expected_domain_hit"] is True
    assert rows[("fusion", "q-asyncio")]["fusion"]["providers_tried"] == ["exa", "firecrawl"]
    assert rows[("fusion", "q-asyncio")]["fusion"]["providers_succeeded"] == [
        "exa",
        "firecrawl",
    ]
    assert rows[("fusion", "q-asyncio")]["fusion"]["low_confidence"] is False
    assert calls == {"exa": 2, "firecrawl": 2}
    summary = search["summary"]
    assert summary["exa"]["estimated_api_calls"] == 1
    assert summary["firecrawl"]["estimated_api_calls"] == 1
    assert summary["fusion"]["estimated_api_calls"] == 2
    assert summary["exa"]["estimated_api_cost"] == pytest.approx(0.01)
    assert summary["firecrawl"]["estimated_api_cost"] == pytest.approx(0.02)
    assert summary["fusion"]["estimated_api_cost"] == pytest.approx(0.03)
    assert summary["fusion"]["low_confidence_queries"] == 0
    assert summary["exa"]["qrels_queries"] == 1
    assert summary["exa"]["ndcg_at_k"] == pytest.approx(1.0)
    assert summary["firecrawl"]["ndcg_at_k"] == pytest.approx(0.6309)
    assert summary["fusion"]["ndcg_at_k"] == pytest.approx(1.0)
    assert summary["fusion"]["mrr"] == pytest.approx(1.0)
    assert summary["fusion"]["hit_at_k"] == pytest.approx(1.0)
    assert summary["fusion"]["qrels_coverage"] == 1.0
    assert summary["fusion"]["latency_ms"]["count"] == 1
    assert isinstance(summary["fusion"]["mean_latency_ms"], int)
    assert search["pricing"]["tier"] == "anonymous_free"
    observations, recommendations = report["observations"], report["recommendations"]
    assert any("搜索单源/融合" in item for item in observations)
    assert any("exa: 成功率 1.0, nDCG@10 1.0" in item for item in observations)
    assert any("暂不建议" in item for item in recommendations)
    rendered = benchmark.render_markdown(report)
    assert "真实公网基准报告" in rendered
    assert "搜索：单源与融合" in rendered
    assert "非账单" in rendered
    assert "Noise" not in rendered
    # 报告中不包含原始结果 snippet/title 或内部正文，只含指标与公开 qrels URL。
    serialized = json.dumps(report, ensure_ascii=False, allow_nan=False)
    assert "\"snippet\"" not in serialized
    assert relevant in serialized


def test_run_live_search_records_provider_failure_redacted_and_counts_failed_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relevant = "https://docs.python.org/3/library/asyncio.html"
    calls: dict[str, int] = {}
    lock = threading.Lock()

    def fake_search(name: str, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        with lock:
            calls[name] = calls.get(name, 0) + 1
        if name == "exa":
            raise RuntimeError(
                "HTTP 429 Authorization: Bearer sk-live-secret999 "
                "https://api.example/x?api_key=hidden123"
            )
        return [{"url": relevant, "title": "Python asyncio docs", "snippet": "official", "provider": "firecrawl"}]

    monkeypatch.setattr(live, "_search_anonymous", fake_search)
    report = live.run_live_benchmark(
        allow_live=True, manifest_path=_search_manifest(tmp_path)
    )
    search = report["search"]
    rows = {(row["mode"], row["query_id"]): row for row in search["queries"]}
    exa_row = rows[("exa", "q-asyncio")]
    assert exa_row["success"] is False
    assert exa_row["result_count"] == 0
    assert "[REDACTED]" in exa_row["error"]
    assert "sk-live-secret999" not in exa_row["error"]
    assert "hidden123" not in exa_row["error"]
    fusion_row = rows[("fusion", "q-asyncio")]
    assert fusion_row["success"] is True
    assert fusion_row["fusion"]["providers_tried"] == ["exa", "firecrawl"]
    assert fusion_row["fusion"]["providers_succeeded"] == ["firecrawl"]
    assert fusion_row["fusion"]["low_confidence"] is True
    failure = fusion_row["fusion"]["provider_failures"][0]
    assert failure["provider"] == "exa"
    assert "sk-live-secret999" not in failure["error"]
    assert "hidden123" not in failure["error"]
    assert calls == {"exa": 2, "firecrawl": 2}
    summary = search["summary"]
    assert summary["exa"]["success_rate"] == 0.0
    assert summary["exa"]["estimated_api_calls"] == 1
    assert summary["fusion"]["estimated_api_calls"] == 2
    # 失败/限流的 exa 尝试仍计 1 次调用：fusion = exa 0.01 + firecrawl 0.02 = 0.03
    assert summary["fusion"]["estimated_api_cost"] == pytest.approx(0.03)
    assert summary["fusion"]["low_confidence_queries"] == 1
    assert summary["exa"]["ndcg_at_k"] == 0.0
    assert summary["firecrawl"]["ndcg_at_k"] == pytest.approx(1.0)
    assert summary["fusion"]["ndcg_at_k"] == pytest.approx(1.0)
    serialized = json.dumps(report, ensure_ascii=False, allow_nan=False)
    assert "sk-live-secret999" not in serialized
    assert "hidden123" not in serialized


def test_unknown_rate_yields_null_estimated_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relevant = "https://docs.python.org/3/library/asyncio.html"
    monkeypatch.setattr(
        live,
        "_search_anonymous",
        lambda name, query, **kwargs: [
            {"url": relevant, "title": "docs", "snippet": "docs", "provider": name}
        ],
    )
    report = live.run_live_benchmark(
        allow_live=True,
        manifest_path=_search_manifest(tmp_path, rates={"exa": None, "firecrawl": 0.0}),
    )
    summary = report["search"]["summary"]
    assert summary["exa"]["estimated_api_cost"] is None
    assert summary["firecrawl"]["estimated_api_cost"] == 0.0
    assert summary["fusion"]["estimated_api_cost"] is None


# ---------------------------------------------------------------------------
# 抓取安全路由、正文/结构/失败控制评分
# ---------------------------------------------------------------------------


def _attempt(
    rc: int,
    content: str = "",
    *,
    method: str = "python-http",
    error: str = "",
    http_status: int = 200,
    content_type: str = "text/html",
) -> live.FetchAttempt:
    return live.FetchAttempt(
        rc=rc,
        content=content,
        elapsed_ms=5,
        method=method,
        http_status=http_status,
        content_type=content_type,
        final_url="https://example.com/",
        error=error,
    )


def test_smart_quality_ok_uses_http_only_and_never_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, bool]] = []

    def fake_run(
        mode: str, url: str, *, timeout_seconds: float, retries: int, compress: bool = True
    ) -> live.FetchAttempt:
        calls.append((mode, compress))
        return _attempt(0, "<html><body><h1>Good</h1></body></html>")

    monkeypatch.setattr(live, "_run_fetch_once", fake_run)
    monkeypatch.setattr(
        live, "assess_page_quality", lambda raw, content_type: {"verdict": "content", "reasons": []}
    )
    monkeypatch.setattr(live, "_compress_html_to_markdown", lambda raw: "# Good\\n\\nBody")
    execution = live._exec_smart("https://example.com/", 5, 1)
    assert calls == [("get", False)]
    assert execution.rc == 0
    assert execution.method == "python-http"
    assert execution.content.startswith("# Good")
    assert execution.browser_attempted is False
    assert execution.fallback_used is False
    assert execution.quality_verdict == "content"


def test_smart_suspect_shell_escalates_to_explicit_non_stealthy_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, bool]] = []

    def fake_run(
        mode: str, url: str, *, timeout_seconds: float, retries: int, compress: bool = True
    ) -> live.FetchAttempt:
        calls.append((mode, compress))
        if mode == "get":
            return _attempt(0, "<html><body><div id=root></div></body></html>")
        return _attempt(0, "# Rendered\n\nAlbert Einstein", method="scrapling-http")

    monkeypatch.setattr(live, "_run_fetch_once", fake_run)
    monkeypatch.setattr(
        live, "assess_page_quality", lambda raw, content_type: {"verdict": "suspect", "reasons": ["empty shell"]}
    )
    execution = live._exec_smart("https://example.com/", 5, 1)
    assert calls == [("get", False), ("fetch", True)]
    assert execution.rc == 0
    assert execution.method == "scrapling-http"
    assert "Albert Einstein" in execution.content
    assert execution.browser_attempted is True
    assert execution.fallback_used is False
    assert execution.quality_verdict == "suspect"
    assert execution.quality_reasons == ["empty shell"]


def test_smart_browser_failure_falls_back_to_http_content_with_redacted_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, bool]] = []

    def fake_run(
        mode: str, url: str, *, timeout_seconds: float, retries: int, compress: bool = True
    ) -> live.FetchAttempt:
        calls.append((mode, compress))
        if mode == "get":
            return _attempt(0, "<html><body>raw shell</body></html>")
        return _attempt(
            1,
            "",
            error="browser launch failed Authorization: Bearer sk-browsersecret123",
        )

    monkeypatch.setattr(live, "_run_fetch_once", fake_run)
    monkeypatch.setattr(live, "assess_page_quality", lambda raw, content_type: {"verdict": "suspect", "reasons": []})
    monkeypatch.setattr(live, "_compress_html_to_markdown", lambda raw: "# Raw Fallback")
    execution = live._exec_smart("https://example.com/", 5, 1)
    assert calls == [("get", False), ("fetch", True)]
    assert execution.rc == 0
    assert execution.method == "python-http"
    assert execution.content == "# Raw Fallback"
    assert execution.browser_attempted is True
    assert execution.fallback_used is True
    assert "sk-browsersecret123" not in execution.browser_error
    assert "[REDACTED]" in execution.browser_error


def test_smart_get_network_failure_escalates_without_assessing_quality(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, bool]] = []

    def fake_run(
        mode: str, url: str, *, timeout_seconds: float, retries: int, compress: bool = True
    ) -> live.FetchAttempt:
        calls.append((mode, compress))
        if mode == "get":
            return _attempt(1, "", error="connection reset", http_status=0)
        return _attempt(0, "# Browser Body", method="scrapling-http")

    def fail_assess(raw: str, content_type: str) -> dict[str, Any]:
        raise AssertionError("quality should not be assessed without raw content")

    monkeypatch.setattr(live, "_run_fetch_once", fake_run)
    monkeypatch.setattr(live, "assess_page_quality", fail_assess)
    execution = live._exec_smart("https://example.com/", 5, 1)
    assert calls == [("get", False), ("fetch", True)]
    assert execution.rc == 0
    assert execution.method == "scrapling-http"
    assert execution.content == "# Browser Body"
    assert execution.browser_attempted is True
    assert execution.quality_verdict == ""


def test_smart_robots_or_policy_denial_does_not_attempt_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(
        mode: str, url: str, *, timeout_seconds: float, retries: int, compress: bool = True
    ) -> live.FetchAttempt:
        assert mode == "get"
        assert compress is False
        return _attempt(4, "", error="robots.txt 禁止抓取", http_status=403)

    monkeypatch.setattr(live, "_run_fetch_once", fake_run)
    execution = live._exec_smart("https://example.com/", 5, 1)
    assert execution.rc == 4
    assert execution.content == ""
    assert execution.browser_attempted is False
    assert "robots.txt" in execution.error


def test_fetch_once_rejects_private_url_and_stealthy_without_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[object] = []

    def forbidden(*args: object, **kwargs: object) -> object:
        launched.append((args, kwargs))
        raise AssertionError("subprocess must not be launched for rejected URLs")

    monkeypatch.setattr(live.subprocess, "run", forbidden)
    monkeypatch.setattr(live, "_find_bash", forbidden)
    for url in (
        "http://127.0.0.1/secret",
        "http://10.0.0.1/",
        "http://192.168.1.10/",
        "http://localhost/",
        "http://[::1]/",
    ):
        with pytest.raises(ValueError, match="公网"):
            live._run_fetch_once("get", url, timeout_seconds=1, retries=1)
    with pytest.raises(ValueError, match="不允许"):
        live._run_fetch_once("stealthy", "https://example.com/", timeout_seconds=1, retries=1)
    assert launched == []


def test_fetch_once_uses_current_python_for_fetch_script(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_run(command: list[str], **kwargs: Any) -> Any:
        captured["command"] = command
        captured["kwargs"] = kwargs
        captured["env"] = kwargs.get("env", {})
        return subprocess.CompletedProcess(command, 4, stdout="", stderr="robots denied")

    monkeypatch.setattr(live, "_find_bash", lambda: "bash")
    monkeypatch.setattr(live.subprocess, "run", fake_run)
    monkeypatch.setattr(live, "url_policy_error", lambda url, **kwargs: None)
    attempt = live._run_fetch_once(
        "get", "https://example.com/", timeout_seconds=5, retries=1, compress=False
    )
    assert attempt.rc == 4
    assert captured["env"]["SMART3W_PYTHON"] == sys.executable
    assert "--no-compress" in captured["command"]
    assert "--http-meta" in captured["command"]
    assert captured["kwargs"]["cwd"] == str(Path(live.__file__).resolve().parent)


def test_fetch_once_rejects_policy_error_before_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy_calls: list[tuple[str, bool]] = []
    launched: list[object] = []

    def policy(url: str, **kwargs: Any) -> str:
        policy_calls.append((url, bool(kwargs.get("allow_private"))))
        return "目标主机解析到内网/保留地址，已拦截: 10.0.0.5"

    def forbidden(*args: object, **kwargs: object) -> object:
        launched.append((args, kwargs))
        raise AssertionError("subprocess must not be launched when URL policy rejects")

    monkeypatch.setattr(live, "url_policy_error", policy)
    monkeypatch.setattr(live.subprocess, "run", forbidden)
    monkeypatch.setattr(live, "_find_bash", forbidden)
    attempt = live._run_fetch_once(
        "get", "https://public.example/page", timeout_seconds=5, retries=1
    )
    assert attempt.rc == 2
    assert attempt.content == ""
    assert attempt.method == "unknown"
    assert attempt.http_status is None
    assert attempt.final_url == "https://public.example/page"
    assert "URL 策略拒绝" in attempt.error
    assert "内网" in attempt.error
    assert policy_calls == [("https://public.example/page", False)]
    assert launched == []


def test_fetch_once_rejects_dns_private_resolution_via_production_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import smart3w_url_utils as url_utils

    monkeypatch.setattr(url_utils, "resolve_target_ips", lambda host: ["10.1.2.3"])
    launched: list[object] = []

    def forbidden(*args: object, **kwargs: object) -> object:
        launched.append((args, kwargs))
        raise AssertionError("subprocess must not be launched for private DNS resolution")

    monkeypatch.setattr(live.subprocess, "run", forbidden)
    monkeypatch.setattr(live, "_find_bash", forbidden)
    attempt = live._run_fetch_once(
        "smart", "https://rebind.example/page", timeout_seconds=5, retries=1
    )
    assert attempt.rc == 2
    assert attempt.content == ""
    assert "URL 策略拒绝" in attempt.error
    assert "内网" in attempt.error
    assert "10.1.2.3" in attempt.error
    assert launched == []


def test_fetch_once_policy_exception_fails_closed_without_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[object] = []

    def explode(url: str, **kwargs: Any) -> str:
        raise RuntimeError("resolver exploded")

    def forbidden(*args: object, **kwargs: object) -> object:
        launched.append((args, kwargs))
        raise AssertionError("subprocess must not be launched when policy check raises")

    monkeypatch.setattr(live, "url_policy_error", explode)
    monkeypatch.setattr(live.subprocess, "run", forbidden)
    monkeypatch.setattr(live, "_find_bash", forbidden)
    attempt = live._run_fetch_once(
        "fetch", "https://public.example/page", timeout_seconds=5, retries=1
    )
    assert attempt.rc == 2
    assert attempt.content == ""
    assert "策略" in attempt.error
    assert launched == []


def test_live_benchmark_cli_main_delegates_and_help_works(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[str] | None] = []

    def fake_main(argv: list[str] | None = None) -> int:
        seen.append(argv)
        return 7

    monkeypatch.setattr(benchmark, "main", fake_main)
    assert live.main(["--live"]) == 7
    assert seen == [["--live"]]
    assert capsys.readouterr().out == ""

    completed = subprocess.run(
        [sys.executable, "-m", "smart3w_live_benchmark", "--help"],
        cwd=str(Path(live.__file__).resolve().parent),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "usage:" in completed.stdout.lower()
    assert "--live" in completed.stdout
    assert "--live-manifest" in completed.stdout


def test_live_benchmark_cli_live_fixture_routing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _disabled_manifest(tmp_path)
    rc = live.main(["--live", "--live-manifest", str(manifest), "--json", "-"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["benchmark"] == live.LIVE_BENCHMARK_NAME
    assert payload["mode"] == "live"
    assert payload["allow_live"] is True
    assert payload["network_used"] is False

    # 离线模式不允许 live 专属参数，确保入口确实委托了 benchmark 的参数解析。
    rc = live.main(["--live-manifest", str(manifest)])
    assert rc == 2
    assert "仅在显式" in capsys.readouterr().err


def test_exec_fetch_marks_explicit_browser_attempt_even_when_dependency_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        live,
        "_run_fetch_once",
        lambda mode, url, **kwargs: _attempt(
            1,
            error="scrapling 不可用 Authorization: Bearer sk-scraplingsecret123",
            http_status=0,
        ),
    )
    execution = live._exec_fetch("https://example.com/", 5, 1)
    assert execution.rc == 1
    assert execution.content == ""
    assert execution.browser_attempted is True
    assert "sk-scraplingsecret123" not in execution.browser_error
    assert "[REDACTED]" in execution.browser_error


def test_exec_get_never_marks_browser_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        live,
        "_run_fetch_once",
        lambda mode, url, **kwargs: _attempt(0, "# HTTP Body"),
    )
    execution = live._exec_get("https://example.com/", 5, 1)
    assert execution.rc == 0
    assert execution.content == "# HTTP Body"
    assert execution.browser_attempted is False
    assert execution.browser_error == ""


def test_evaluate_fetch_sample_recall_accuracy_structure_thresholds() -> None:
    sample = {
        "expected_terms": [
            {"name": "alpha", "any": ["Alpha"]},
            {"name": "missing", "any": ["Delta"]},
        ],
        "forbidden_terms": ["Forbidden", "Absent"],
        "structure_expectations": {"headings": 1, "links": 2},
        "expect_success": True,
    }
    content = "# Title\n\nAlpha Beta\n\n[link](https://example.com)\n\nForbidden"
    execution = live.ModeExecution(
        rc=0,
        content=content,
        elapsed_ms=42,
        method="python-http",
        http_status=200,
        content_type="text/html",
        final_url="https://example.com/",
        error="",
    )
    thresholds = {"recall": 0.8, "accuracy": 0.8, "structure": 0.8}
    row, returned = live._evaluate_fetch_sample(sample, "get", execution, thresholds)
    assert returned == content
    assert row["success"] is False
    assert row["recall"] == 0.5
    assert row["accuracy"] == 0.5
    assert row["structure_fidelity"] == 0.5
    assert row["matched_term_groups"] == ["alpha"]
    assert row["missing_term_groups"] == ["missing"]
    assert row["forbidden_terms_found"] == ["Forbidden"]
    assert row["structure_passed"] == ["headings"]
    assert row["structure_failed"] == ["links"]
    assert row["failure_reasons"] == [
        "recall_below_threshold",
        "accuracy_below_threshold",
        "structure_below_threshold",
    ]
    assert row["content_bytes"] == len(content.encode("utf-8"))
    assert row["content_sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert row["method"] == "python-http"
    assert row["latency_ms"] == 42
    relaxed = live._evaluate_fetch_sample(
        sample, "get", execution, {"recall": 0.5, "accuracy": 0.5, "structure": 0.5}
    )[0]
    assert relaxed["success"] is True
    assert relaxed["failure_reasons"] == []


def test_failure_control_requires_real_failure_without_content_and_status() -> None:
    sample = {
        "expected_terms": [],
        "forbidden_terms": [],
        "structure_expectations": {},
        "expect_success": False,
        "expected_status": 403,
    }
    thresholds = {"recall": 0.8, "accuracy": 0.8, "structure": 0.8}
    denied = live.ModeExecution(
        rc=1,
        content="",
        elapsed_ms=15,
        method=None,
        http_status=403,
        content_type="",
        final_url="https://httpbin.org/status/403",
        error="HTTP 403 Authorization: Bearer sk-secret12345",
    )
    row, _ = live._evaluate_fetch_sample(sample, "get", denied, thresholds)
    assert row["success"] is True
    assert row["content_recovered"] is False
    assert row["content_sha256"] is None
    assert row["content_bytes"] == 0
    assert row["failure_reasons"] == []
    assert "sk-secret12345" not in row["error"]
    # 意外产出正文：不能因为“没抛异常”或内容非空而算作失败控制成功。
    unexpected = live.ModeExecution(
        rc=0,
        content="# Fake error page",
        elapsed_ms=5,
        method="python-http",
        http_status=200,
        content_type="text/html",
        final_url="https://httpbin.org/status/403",
        error="",
    )
    bad_row, _ = live._evaluate_fetch_sample(sample, "get", unexpected, thresholds)
    assert bad_row["success"] is False
    assert "failure_control_expected_but_got_content_or_2xx" in bad_row["failure_reasons"]
    wrong_status = live.ModeExecution(
        rc=1,
        content="",
        elapsed_ms=5,
        method=None,
        http_status=500,
        content_type="",
        final_url="https://httpbin.org/status/403",
        error="HTTP 500",
    )
    mismatch_row, _ = live._evaluate_fetch_sample(sample, "get", wrong_status, thresholds)
    assert mismatch_row["success"] is False
    assert mismatch_row["failure_reasons"] == ["unexpected_status"]


# ---------------------------------------------------------------------------
# 抓取 live 报告、fixture 录制、JS 汇总与 CLI
# ---------------------------------------------------------------------------


def _fetch_manifest(tmp_path: Path) -> Path:
    return _write_manifest(
        tmp_path,
        {
            "schema_version": 1,
            "name": "mock-fetch-live",
            "description": "mock fetch, no network",
            "search": {"enabled": False},
            "fetch": {
                "enabled": True,
                "timeout_seconds": 5,
                "retries": 1,
                "samples": [
                    {
                        "id": "public-static",
                        "url": "https://example.com/",
                        "kind": "static",
                        "modes": ["get", "smart"],
                        "expect_success": True,
                        "expected_terms": [{"name": "title", "any": ["Good"]}],
                        "forbidden_terms": ["Denied"],
                        "structure_expectations": {"headings": 1},
                        "public_fixture": True,
                    },
                    {
                        "id": "js-app",
                        "url": "https://spa.example.org/app",
                        "kind": "js",
                        "modes": ["get", "fetch"],
                        "expect_success": True,
                        "expected_terms": [{"name": "rendered", "any": ["Rendered"]}],
                        "forbidden_terms": ["Denied"],
                        "structure_expectations": {"headings": 1},
                        "public_fixture": False,
                    },
                    {
                        "id": "denied",
                        "url": "https://httpbin.org/status/403",
                        "kind": "failure_control",
                        "modes": ["get"],
                        "expect_success": False,
                        "expected_status": 403,
                        "expected_terms": [],
                        "forbidden_terms": [],
                        "structure_expectations": {},
                        "public_fixture": False,
                    },
                ],
            },
        },
    )


def test_run_live_fetch_report_js_summary_fixture_privacy_and_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "_execute_fetch_mode", _mock_fetch_execute)
    fixtures_dir = tmp_path / "fixtures"
    report = live.run_live_benchmark(
        allow_live=True,
        manifest_path=_fetch_manifest(tmp_path),
        record_fixtures=fixtures_dir,
    )
    assert report["search"] == {"enabled": False}
    assert report["suites_run"] == ["fetch"]
    assert report["network_used"] is True
    fetch = report["fetch"]
    summary = fetch["summary"]
    assert summary["by_mode"]["get"]["attempted"] == 2
    assert summary["by_mode"]["get"]["successes"] == 1
    assert summary["by_mode"]["get"]["success_rate"] == 0.5
    assert summary["by_mode"]["smart"]["successes"] == 1
    assert summary["by_mode"]["smart"]["attempted"] == 1
    assert summary["by_mode"]["fetch"]["successes"] == 1
    assert summary["by_mode"]["fetch"]["attempted"] == 1
    assert summary["js_by_mode"]["get"]["attempted"] == 1
    assert summary["js_by_mode"]["get"]["successes"] == 0
    assert summary["js_by_mode"]["fetch"]["attempted"] == 1
    assert summary["js_by_mode"]["fetch"]["successes"] == 1
    assert summary["js_by_mode"]["smart"]["attempted"] == 0
    assert summary["static_by_mode"]["get"]["successes"] == 1
    assert summary["static_by_mode"]["get"]["attempted"] == 1
    assert summary["failure_controls"]["attempted"] == 1
    assert summary["failure_controls"]["successes"] == 1

    samples = {sample["id"]: sample for sample in fetch["samples"]}
    static_rows = {row["mode"]: row for row in samples["public-static"]["results"]}
    public_content = _public_content()
    for mode in ("get", "smart"):
        row = static_rows[mode]
        assert row["success"] is True
        assert row["expect_success"] is True
        assert row["recall"] == 1.0
        assert row["accuracy"] == 1.0
        assert row["structure_fidelity"] == 1.0
        assert row["content_bytes"] == len(public_content.encode("utf-8"))
        assert row["content_sha256"] == hashlib.sha256(public_content.encode("utf-8")).hexdigest()
        assert row["error"] == ""
    js_rows = {row["mode"]: row for row in samples["js-app"]["results"]}
    assert js_rows["get"]["success"] is False
    assert js_rows["get"]["recall"] == 0.0
    assert "recall_below_threshold" in js_rows["get"]["failure_reasons"]
    assert js_rows["fetch"]["success"] is True
    assert js_rows["fetch"]["recall"] == 1.0
    assert js_rows["fetch"]["method"] == "scrapling-http"
    control = samples["denied"]["results"][0]
    assert control["success"] is True
    assert control["expect_success"] is False
    assert control["content_recovered"] is False
    assert control["content_sha256"] is None
    assert control["http_status"] == 403
    assert "sk-supersecret123" not in control["error"]
    assert "deniedsecret999" not in control["error"]

    fixture_files = sorted(path.name for path in fixtures_dir.glob("*.json"))
    assert fixture_files == ["public-static--get.json", "public-static--smart.json"]
    assert len(fetch["fixtures_recorded"]) == 2
    for path in fixtures_dir.glob("*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["kind"] == "smart3w-live-public-fixture"
        assert payload["url"] == "https://example.com/"
        assert payload["content_bytes"] == len(public_content.encode("utf-8"))
        assert payload["content_sha256"] == hashlib.sha256(public_content.encode("utf-8")).hexdigest()
        assert len(payload["excerpt"]) <= 4000
        assert payload["excerpt_truncated"] is True
        assert "# Good" in payload["excerpt"]
        assert "[REDACTED]" in payload["excerpt"]
        for leaked in (
            "sk-supersecret123",
            "fixturetoken999",
            "<script>",
            "alert('x')",
            "BODY_SENTINEL_UNIQUE",
        ):
            assert leaked not in payload["excerpt"]

    serialized = json.dumps(report, ensure_ascii=False, allow_nan=False)
    for leaked in (
        "sk-supersecret123",
        "fixturetoken999",
        "deniedsecret999",
        "BODY_SENTINEL_UNIQUE",
        "<script>",
        "alert('x')",
    ):
        assert leaked not in serialized
    assert "content_sha256" in serialized
    markdown = benchmark.render_markdown(report)
    assert "真实公网基准报告" in markdown
    assert "JS 样本" in markdown
    assert "失败控制样本" in markdown
    assert "已录制脱敏公开 fixtures" in markdown
    assert "public-static--get.json" in markdown
    assert "sk-supersecret123" not in markdown
    assert "BODY_SENTINEL_UNIQUE" not in markdown
    assert any("JS 样本成功率" in item for item in report["observations"])
    assert any("抓取默认继续保持" in item for item in report["recommendations"])
    # 本 mock 的 JS 样本只测 get/fetch，没有 smart：不应误报智能路由门控结论。
    assert not any("未触发浏览器升级" in item for item in report["observations"])


def test_observations_flag_smart_routing_gate_miss_without_escalation() -> None:
    from smart3w_live_benchmark import _build_observations

    report = {
        "search": {"enabled": False},
        "fetch": {
            "enabled": True,
            "summary": {
                "js_by_mode": {
                    "get": {"attempted": 2, "successes": 0, "success_rate": 0.0, "mean_latency_ms": 10},
                    "smart": {
                        "attempted": 2,
                        "successes": 0,
                        "success_rate": 0.0,
                        "mean_latency_ms": 12,
                        "browser_attempted": 0,
                    },
                    "fetch": {"attempted": 2, "successes": 0, "success_rate": 0.0, "mean_latency_ms": 99},
                },
                "by_mode": {},
                "failure_controls": {"attempted": 0},
            },
        },
    }
    observations, recommendations = _build_observations(report)
    assert any("browser_attempted=0" in item and "page_quality" in item for item in observations)
    assert any("改进 page_quality" in item for item in recommendations)


def test_observations_report_successful_gate_escalation_and_browser_diagnostics() -> None:
    from smart3w_live_benchmark import _build_observations

    report = {
        "search": {"enabled": False},
        "fetch": {
            "enabled": True,
            "summary": {
                "js_by_mode": {
                    "get": {"attempted": 3, "successes": 1, "success_rate": 0.3333},
                    "smart": {
                        "attempted": 3,
                        "successes": 2,
                        "success_rate": 0.6667,
                        "browser_attempted": 2,
                    },
                },
                "by_mode": {
                    "get": {"browser_attempted": 0, "browser_failures": 0},
                    "smart": {"browser_attempted": 2, "browser_failures": 0},
                    "fetch": {"browser_attempted": 2, "browser_failures": 0},
                },
                "failure_controls": {"attempted": 1},
            },
        },
    }
    observations, recommendations = _build_observations(report)
    assert any(
        "智能路由在 JS 样本上触发浏览器渲染升级 2 次" in item
        and "成功数 2 vs HTTP-only 1（+1）" in item
        and "真实页面生效" in item
        for item in observations
    )
    assert not any("未触发浏览器升级" in item for item in observations)
    assert any("按质量门控升级浏览器" in item for item in recommendations)
    assert any(
        "显式浏览器导航/执行未见失败" in item
        and "尝试 4 次" in item
        and "抽取洁净度" in item
        for item in recommendations
    )
    assert not any("显式浏览器样本失败" in item for item in recommendations)


def test_observations_distinguish_browser_failures_and_absent_attempts() -> None:
    from smart3w_live_benchmark import _build_observations

    def build(by_mode: dict) -> list[str]:
        report = {
            "search": {"enabled": False},
            "fetch": {
                "enabled": True,
                "summary": {
                    "js_by_mode": {},
                    "by_mode": by_mode,
                    "failure_controls": {"attempted": 0},
                },
            },
        }
        _observations, recommendations = _build_observations(report)
        return recommendations

    failed = build({"fetch": {"browser_attempted": 2, "browser_failures": 1}})
    assert any("其中 1 次导航/执行失败" in item and "Chrome/Playwright/代理" in item for item in failed)
    assert not any("导航/执行未见失败" in item for item in failed)

    cold = build({"smart": {"browser_attempted": 2, "browser_failures": 2}})
    assert any("其中 2 次导航/执行失败" in item for item in cold)

    unused = build({"smart": {"browser_attempted": 0, "browser_failures": 0}})
    assert any("本轮没有浏览器尝试" in item and "暂无显式渲染可用性证据" in item for item in unused)
    assert not any("导航/执行未见失败" in item for item in unused)


def test_cli_live_disabled_manifest_json_alias_and_write_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = benchmark.build_parser()
    defaults = parser.parse_args([])
    assert defaults.live is False
    assert defaults.live_manifest is None
    assert defaults.write_report is None
    manifest = _disabled_manifest(tmp_path)

    rc = benchmark.main(["--live", "--live-manifest", str(manifest), "--json", "-"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["benchmark"] == live.LIVE_BENCHMARK_NAME
    assert payload["mode"] == "live"
    assert payload["allow_live"] is True
    assert payload["network_used"] is False
    assert payload["suites_run"] == []
    markdown = benchmark.render_markdown(payload)
    assert "搜索（未启用）" in markdown
    assert "抓取（未启用）" in markdown

    # --allow-live 是 --live 的别名；--write-report 无后缀写 JSON 并派生同名 .md。
    report_base = tmp_path / "live_report"
    rc = benchmark.main(
        [
            "--allow-live",
            "--live-manifest",
            str(manifest),
            "--write-report",
            str(report_base),
        ]
    )
    assert rc == 0
    assert report_base.is_file()
    markdown_path = report_base.with_suffix(".md")
    assert markdown_path.is_file()
    written = json.loads(report_base.read_text(encoding="utf-8"))
    assert written["allow_live"] is True
    assert "真实公网基准报告" in markdown_path.read_text(encoding="utf-8")
    capsys.readouterr()

    # --write-report 指向 .md 时只写 Markdown。
    only_md = tmp_path / "only.md"
    rc = benchmark.main(
        ["--live", "--live-manifest", str(manifest), "--write-report", str(only_md)]
    )
    assert rc == 0
    assert only_md.is_file()
    assert not (tmp_path / "only.json").exists()
    capsys.readouterr()

    # 显式 --json/--markdown 优先于 --write-report 的派生。
    explicit_json = tmp_path / "explicit.json"
    explicit_md = tmp_path / "explicit.md"
    rc = benchmark.main(
        [
            "--live",
            "--live-manifest",
            str(manifest),
            "--write-report",
            str(tmp_path / "ignored_base"),
            "--json",
            str(explicit_json),
            "--markdown",
            str(explicit_md),
        ]
    )
    assert rc == 0
    assert explicit_json.is_file()
    assert explicit_md.is_file()
    assert not (tmp_path / "ignored_base").exists()


def test_cli_without_live_rejects_live_only_args_and_live_does_not_mix_offline_suite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = _disabled_manifest(tmp_path)
    rc = benchmark.main(["--live-manifest", str(manifest)])
    assert rc == 2
    assert "仅在显式" in capsys.readouterr().err
    rc = benchmark.main(["--record-fixtures", str(tmp_path / "fix")])
    assert rc == 2
    assert "仅在显式" in capsys.readouterr().err
    # --live 带离线 --suite 会在触网前失败。
    rc = benchmark.main(["--live", "--live-manifest", str(manifest), "--suite", "search"])
    assert rc == 2
    assert "不支持同时使用" in capsys.readouterr().err
    rc = benchmark.main(["--write-report", "-"])
    assert rc == 2
    assert "--write-report 需要文件路径" in capsys.readouterr().err
