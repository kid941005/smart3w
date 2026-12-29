"""已抓正文全文检索（smart3w_cache_search / smart3w_fulltext）回归测试（无网络）。"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import smart3w_fetch_cache as fetch_cache  # noqa: E402
from smart3w_fulltext import (  # noqa: E402
    BM25_B,
    BM25_K1,
    ENGINE,
    has_searchable_tokens,
    looks_like_raw_html,
    make_snippet,
    search_entries,
    tokenize,
)
from smart3w_mcp_tools import __all__ as tool_exports  # noqa: E402
from smart3w_mcp_tools import smart3w_cache_search  # noqa: E402


def _entry(
    url: str,
    content: Any,
    *,
    stored_at: float | None = None,
    title: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    if stored_at is None:
        stored_at = time.time()
    result: dict[str, Any] = {
        "success": True,
        "url": url,
        "mode": "get",
        "method": "http",
        "content": content,
        "total_length": len(content) if isinstance(content, str) else 0,
    }
    if title is not None:
        result["title"] = title
    result.update(extra)
    return {"stored_at": stored_at, "result": result}


def _write_cache(path: Path, entries: dict[str, Any]) -> None:
    path.write_text(
        json.dumps({"version": 1, "entries": entries}, ensure_ascii=False),
        encoding="utf-8",
    )


def _configure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entries: dict[str, Any] | None = None,
    *,
    name: str = "fetch-cache.json",
) -> Path:
    cache = tmp_path / name
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(cache))
    monkeypatch.delenv(fetch_cache.LOCK_TIMEOUT_ENV, raising=False)
    if entries is not None:
        _write_cache(cache, entries)
    return cache


# ---------------------------------------------------------------------------
# 分词与片段
# ---------------------------------------------------------------------------


def test_tokenize_mixed_english_cjk_and_casefold() -> None:
    assert tokenize("Hello 世界，foo_bar 123") == ["hello", "世", "世界", "界", "foo", "bar", "123"]
    assert tokenize("中文关键词abc") == [
        "中", "中文", "文", "文关", "关", "关键", "键", "键词", "词", "abc",
    ]
    assert tokenize("ＡＢＣ　测试") == ["abc", "测", "测试", "试"]
    assert tokenize("") == []
    assert tokenize(None) == []  # type: ignore[arg-type]
    assert has_searchable_tokens("hello") is True
    assert has_searchable_tokens("中文") is True
    assert has_searchable_tokens("，。！") is False


def test_snippet_bounds_context_and_ellipsis() -> None:
    long_text = ("intro " * 100) + "needle TARGET keyword appears here " + ("tail " * 100)
    for budget in (80, 120, 300):
        snippet = make_snippet(long_text, ["TARGET"], budget)
        assert len(snippet) <= budget
        assert "target" in snippet.lower()
        assert "…" in snippet
        assert len(snippet) < len(long_text)
    near_start = make_snippet(("TARGET " + "x " * 500), ["TARGET"], 80)
    assert near_start.startswith("TARGET")
    assert len(near_start) <= 80 and near_start.endswith("…")
    no_hit = make_snippet(long_text, ["missingterm"], 80)
    assert len(no_hit) <= 80 and no_hit.endswith("…")
    assert make_snippet("  short   text  ", ["short"], 80) == "short text"
    assert make_snippet("short text", ["short"], 80) == "short text"
    assert len(make_snippet(long_text, ["needle"], 2000)) <= 2000


# ---------------------------------------------------------------------------
# BM25 排序、多关键词、中文
# ---------------------------------------------------------------------------


def test_english_bm25_ranks_repeated_short_doc_first(monkeypatch, tmp_path) -> None:
    now = time.time()
    entries = {
        "a": _entry("https://example.com/a", "python python python async fetching", stored_at=now - 10),
        "b": _entry(
            "https://example.com/b",
            "python guide " + "filler " * 40 + "python maybe",
            stored_at=now - 20,
        ),
        "c": _entry("https://example.com/c", "javascript only", stored_at=now - 30),
    }
    _configure(monkeypatch, tmp_path, entries)
    out = smart3w_cache_search("python")
    assert out["success"] is True
    assert out["engine"] == ENGINE == "cache-bm25"
    assert out["cached_only"] is True
    assert out["cache_entries"] == 3 and out["searched_entries"] == 3
    assert out["result_count"] == 2 == len(out["results"])
    urls = [row["url"] for row in out["results"]]
    assert urls == ["https://example.com/a", "https://example.com/b"]
    first, second = out["results"]
    assert first["score"] > second["score"] > 0
    assert first["matched_terms"] == ["python"]
    assert first["content_length"] == len(entries["a"]["result"]["content"])
    assert first["stored_at"] == pytest.approx(now - 10)
    assert first["age_seconds"] >= 0
    assert "content" not in first
    assert BM25_K1 == pytest.approx(1.5) and BM25_B == pytest.approx(0.75)


def test_multi_keyword_and_preferred_then_partial_fallback(monkeypatch, tmp_path) -> None:
    entries = {
        "both": _entry("https://example.com/both", "alpha beta gamma"),
        "alpha": _entry("https://example.com/alpha", "alpha " * 20),
        "beta": _entry("https://example.com/beta", "beta only"),
    }
    _configure(monkeypatch, tmp_path, entries)
    full = smart3w_cache_search("alpha beta")
    assert full["success"] is True
    assert [row["url"] for row in full["results"]] == ["https://example.com/both"]
    assert full["results"][0]["matched_terms"] == ["alpha", "beta"]
    partial = smart3w_cache_search("alpha delta")
    assert partial["success"] is True
    urls = [row["url"] for row in partial["results"]]
    assert set(urls) == {"https://example.com/both", "https://example.com/alpha"}
    assert all(row["matched_terms"] == ["alpha"] for row in partial["results"])
    direct = search_entries(entries, "alpha beta")
    assert direct["match_mode"] == "all"
    assert search_entries(entries, "alpha delta")["match_mode"] == "any"
    none = smart3w_cache_search("delta epsilon")
    assert none["success"] is True and none["results"] == [] and none["result_count"] == 0


def test_case_insensitive_and_unicode_query(monkeypatch, tmp_path) -> None:
    entries = {"d": _entry("https://example.com/d", "Python 异步抓取 Guide")}
    _configure(monkeypatch, tmp_path, entries)
    upper = smart3w_cache_search("PYTHON")
    assert upper["success"] is True and upper["result_count"] == 1
    assert upper["results"][0]["matched_terms"] == ["PYTHON"]
    wide = smart3w_cache_search("ｐｙｔｈｏｎ")
    assert wide["success"] is True and wide["result_count"] == 1
    chinese_and = smart3w_cache_search("异步 抓取")
    assert chinese_and["success"] is True and chinese_and["result_count"] == 1
    assert chinese_and["results"][0]["matched_terms"] == ["异步", "抓取"]
    chinese_partial = smart3w_cache_search("抓取 不存在")
    assert chinese_partial["success"] is True and chinese_partial["result_count"] == 1
    assert chinese_partial["results"][0]["matched_terms"] == ["抓取"]


def test_chinese_keyword_search(monkeypatch, tmp_path) -> None:
    entries = {
        "zh": _entry("https://example.com/zh", "这是关于中文关键词检索的测试页面，包含全文搜索功能。"),
        "other": _entry("https://example.com/other", "完全无关的内容，只有天气。"),
    }
    _configure(monkeypatch, tmp_path, entries)
    out = smart3w_cache_search("中文关键词")
    assert out["success"] is True
    assert [row["url"] for row in out["results"]] == ["https://example.com/zh"]
    assert "中文" in out["results"][0]["snippet"]
    assert out["results"][0]["matched_terms"] == ["中文关键词"]
    single = smart3w_cache_search("搜索")
    assert [row["url"] for row in single["results"]] == ["https://example.com/zh"]
    miss = smart3w_cache_search("量子计算")
    assert miss["success"] is True and miss["results"] == []


# ---------------------------------------------------------------------------
# 片段上限、不返回全文、HTML 过滤
# ---------------------------------------------------------------------------


def test_snippet_limit_and_no_full_content_returned(monkeypatch, tmp_path) -> None:
    prefix = "intro words " * 120
    suffix = "tail words " * 120
    body = prefix + "TARGET keyword appears here " + suffix
    entries = {
        "long": _entry("https://example.com/long", body, title="Long page"),
        "short": _entry("https://example.com/short", "TARGET"),
    }
    _configure(monkeypatch, tmp_path, entries)
    out = smart3w_cache_search("target", max_snippet_chars=120)
    assert out["success"] is True and out["result_count"] == 2
    for row in out["results"]:
        assert len(row["snippet"]) <= 120
        assert "content" not in row
        assert row["content_length"] <= len(body)
    long_row = next(row for row in out["results"] if row["url"].endswith("/long"))
    assert "…" in long_row["snippet"]
    assert "target" in long_row["snippet"].lower()
    assert long_row["title"] == "Long page"
    assert long_row["content_length"] == len(body)
    serialized = json.dumps(out, ensure_ascii=False)
    assert body not in serialized
    assert "intro words intro words intro words intro words intro words" not in serialized
    too_long = smart3w_cache_search("target", max_snippet_chars=2000)
    assert too_long["success"] is True
    assert all(len(row["snippet"]) <= 2000 for row in too_long["results"])


def test_raw_html_filtered_but_markdown_text_and_documents_kept(monkeypatch, tmp_path) -> None:
    entries = {
        "html_full": _entry(
            "https://example.com/html-full",
            "<!DOCTYPE html><html><body><p>python raw html</p></body></html>",
        ),
        "html_fragment": _entry(
            "https://example.com/html-fragment",
            "<!-- lead --><div><span>python</span><p>raw</p></div>",
        ),
        "html_bom": _entry(
            "https://example.com/html-bom",
            "\ufeff<!-- c --><html lang=\"en\"><body>python</body></html>",
        ),
        "html_tags3": _entry(
            "https://example.com/html-tags3",
            "<unknown>python</unknown><div>a</div><p>b</p><span>c</span>",
        ),
        "markdown": _entry(
            "https://example.com/md",
            "# Python Guide\n\nThis is markdown with python content.",
        ),
        "plain": _entry("https://example.com/plain", "Plain text about python."),
        "pdf": _entry(
            "https://example.com/doc.pdf",
            "<table><tr><td>python pdf parsed</td></tr></table>",
            format="pdf",
            document={"kind": "pdf"},
        ),
    }
    _configure(monkeypatch, tmp_path, entries)
    out = smart3w_cache_search("python")
    assert out["success"] is True
    urls = {row["url"] for row in out["results"]}
    assert urls == {
        "https://example.com/md",
        "https://example.com/plain",
        "https://example.com/doc.pdf",
    }
    assert out["cache_entries"] == 7
    assert out["searched_entries"] == 3
    pdf_row = next(row for row in out["results"] if row["url"].endswith(".pdf"))
    assert pdf_row["format"] == "pdf"
    assert looks_like_raw_html(entries["html_full"]["result"]["content"]) is True
    assert looks_like_raw_html(entries["html_fragment"]["result"]["content"]) is True
    assert looks_like_raw_html(entries["html_bom"]["result"]["content"]) is True
    assert looks_like_raw_html(entries["html_tags3"]["result"]["content"]) is True
    assert looks_like_raw_html(entries["markdown"]["result"]["content"]) is False
    assert looks_like_raw_html(
        entries["pdf"]["result"]["content"], entries["pdf"]["result"]
    ) is False


# ---------------------------------------------------------------------------
# 缓存缺失/空/损坏/过期/锁忙/未启用
# ---------------------------------------------------------------------------


def test_missing_cache_returns_empty_and_creates_nothing(monkeypatch, tmp_path) -> None:
    cache = tmp_path / "nested" / "cache.json"
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(cache))
    out = smart3w_cache_search("python")
    assert out == {
        "success": True,
        "results": [],
        "result_count": 0,
        "cache_entries": 0,
        "searched_entries": 0,
        "engine": "cache-bm25",
        "cached_only": True,
    }
    assert not cache.exists() and not cache.parent.exists()
    assert not cache.with_name(cache.name + ".lock").exists()
    assert not cache.with_name(cache.name + ".metrics.json").exists()
    store = fetch_cache.PersistentFetchCache(cache)
    snap = store.snapshot()
    assert snap == {"ok": True, "entries": {}, "corrupt": 0, "exists": False, "expired": 0}
    assert store.snapshot_entries() == {}
    assert not cache.parent.exists()


def test_empty_cache_file_returns_success_empty(monkeypatch, tmp_path) -> None:
    cache = _configure(monkeypatch, tmp_path, {})
    out = smart3w_cache_search("python")
    assert out["success"] is True and out["results"] == [] and out["result_count"] == 0
    assert out["cache_entries"] == 0 and out["searched_entries"] == 0
    store = fetch_cache.PersistentFetchCache(cache)
    snap = store.snapshot()
    assert snap["ok"] is True and snap["exists"] is True and snap["entries"] == {}


@pytest.mark.parametrize(
    "payload",
    [
        b"{not json",
        b"[]",
        b'{"version": 2, "entries": {}}',
        b'{"version": 1, "entries": []}',
        b"\xff\xfe\x00invalid-utf8",
    ],
)
def test_corrupt_cache_returns_cache_unavailable(monkeypatch, tmp_path, payload) -> None:
    cache = tmp_path / "corrupt.json"
    cache.write_bytes(payload)
    monkeypatch.setenv(fetch_cache.FETCH_CACHE_FILE_ENV, str(cache))
    out = smart3w_cache_search("python")
    assert out["success"] is False
    assert out["error_code"] == "CACHE_UNAVAILABLE"
    assert isinstance(out["error"], str) and out["error"]
    assert cache.read_bytes() == payload
    snap = fetch_cache.PersistentFetchCache(cache).snapshot()
    assert snap["ok"] is False and snap["error_code"] == "CACHE_UNAVAILABLE"
    assert fetch_cache.PersistentFetchCache(cache).snapshot_entries() == {}


def test_invalid_and_expired_entries_skipped(monkeypatch, tmp_path) -> None:
    now = time.time()
    entries = {
        "good": _entry("https://example.com/good", "python good", stored_at=now - 10),
        "fail": _entry("https://example.com/fail", "python fail", success=False, stored_at=now - 10),
        "empty": _entry("https://example.com/empty", "   ", stored_at=now - 10),
        "html": _entry("https://example.com/html", "<html><body>python</body></html>", stored_at=now - 10),
        "old": _entry(
            "https://example.com/old",
            "python old",
            stored_at=now - fetch_cache.MAX_PERSIST_AGE_SECONDS - 100,
        ),
        "bad_stored": {"stored_at": True, "result": {"success": True, "content": "python bad"}},
        "non_str_content": _entry("https://example.com/nonstr", ["python"], stored_at=now - 10),
    }
    cache = _configure(monkeypatch, tmp_path, entries)
    store = fetch_cache.PersistentFetchCache(cache)
    snap = store.snapshot(now=now)
    assert snap["ok"] is True
    assert set(snap["entries"]) == {"good", "empty", "html", "non_str_content"}
    assert snap["corrupt"] == 2
    assert snap["expired"] == 1
    out = smart3w_cache_search("python")
    assert out["success"] is True
    assert [row["url"] for row in out["results"]] == ["https://example.com/good"]
    assert out["cache_entries"] == 4
    assert out["searched_entries"] == 1


def test_cache_unavailable_when_env_not_set(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv(fetch_cache.FETCH_CACHE_FILE_ENV, raising=False)
    out = smart3w_cache_search("python")
    assert out["success"] is False
    assert out["error_code"] == "CACHE_UNAVAILABLE"
    assert "未启用持久抓取缓存" in out["error"]


def test_cache_busy_returns_stable_error_without_metrics(monkeypatch, tmp_path) -> None:
    now = time.time()
    entries = {"a": _entry("https://example.com/a", "python busy", stored_at=now)}
    cache = _configure(monkeypatch, tmp_path, entries)
    monkeypatch.setenv(fetch_cache.LOCK_TIMEOUT_ENV, "0.05")
    store = fetch_cache.PersistentFetchCache(cache, lock_timeout=0.05)
    state = store._state()
    state.thread_lock.acquire()
    try:
        snap = store.snapshot()
        out = smart3w_cache_search("python")
    finally:
        state.thread_lock.release()
    assert snap["ok"] is False and snap["error_code"] == "CACHE_BUSY"
    assert out["success"] is False and out["error_code"] == "CACHE_BUSY"
    assert "占用" in out["error"]
    assert store.get_metrics()["lock_timeouts"] == 0
    assert cache.read_bytes() == json.dumps(
        {"version": 1, "entries": entries}, ensure_ascii=False
    ).encode("utf-8")


# ---------------------------------------------------------------------------
# 参数校验、limit、只读、路径安全、MCP 注册/边界包装
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": ""},
        {"query": "   "},
        {"query": 123},
        {"query": None},
        {"query": "，。！"},
        {"query": "x" * 501},
        {"query": "python", "limit": 0},
        {"query": "python", "limit": 21},
        {"query": "python", "limit": True},
        {"query": "python", "limit": "5"},
        {"query": "python", "limit": 5.0},
        {"query": "python", "max_snippet_chars": 79},
        {"query": "python", "max_snippet_chars": 2001},
        {"query": "python", "max_snippet_chars": True},
        {"query": "python", "max_snippet_chars": "300"},
        {"query": "python", "max_snippet_chars": None},
    ],
)
def test_parameter_validation(monkeypatch, tmp_path, kwargs) -> None:
    _configure(monkeypatch, tmp_path, {})
    out = smart3w_cache_search(**kwargs)
    assert out["success"] is False
    assert out["error_code"] == "INVALID_ARGUMENT"
    assert isinstance(out["error"], str) and out["error"]


def test_limit_returns_top_n_results(monkeypatch, tmp_path) -> None:
    entries = {
        f"k{i}": _entry(f"https://example.com/{i}", "python " * (i + 1))
        for i in range(6)
    }
    _configure(monkeypatch, tmp_path, entries)
    out = smart3w_cache_search("python", limit=2)
    assert out["success"] is True and out["result_count"] == 2 and len(out["results"]) == 2
    assert out["results"][0]["url"] == "https://example.com/5"
    assert out["results"][1]["url"] == "https://example.com/4"
    out20 = smart3w_cache_search("python", limit=20)
    assert out20["result_count"] == 6
    assert smart3w_cache_search("python", limit=1)["result_count"] == 1


def test_search_is_read_only_and_returns_independent_snapshot(monkeypatch, tmp_path) -> None:
    now = time.time()
    entries = {
        "a": _entry("https://example.com/a", "python read only cache", stored_at=now),
        "b": _entry("https://example.com/b", "other text", stored_at=now),
    }
    cache = _configure(monkeypatch, tmp_path, entries)
    before_bytes = cache.read_bytes()
    first = smart3w_cache_search("python")
    second = smart3w_cache_search("python")
    assert first["success"] is True and second["success"] is True
    assert cache.read_bytes() == before_bytes
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["fetch-cache.json", "fetch-cache.json.lock"]
    assert not cache.with_name(cache.name + ".metrics.json").exists()
    assert not cache.with_name(cache.name + ".metrics.json.journal").exists()
    lock = cache.with_name(cache.name + ".lock")
    assert lock.stat().st_size == 0
    store = fetch_cache.PersistentFetchCache(cache)
    snap = store.snapshot()
    snap["entries"].clear()
    assert set(store.snapshot()["entries"]) == {"a", "b"}
    assert cache.read_bytes() == before_bytes


def test_only_cache_file_is_read_and_no_path_argument(monkeypatch, tmp_path) -> None:
    import mcp_server  # noqa: F401 - 预热 srv 动态导入，避免干扰读取路径记录

    entries = {"a": _entry("https://example.com/a", "python cache body")}
    cache = _configure(monkeypatch, tmp_path, entries)
    sentinel = tmp_path / "secret.txt"
    sentinel.write_text("python sentinel secret", encoding="utf-8")
    read_paths: list[Path] = []
    original = fetch_cache.PersistentFetchCache._read_file_text_bounded

    def tracked(self):
        read_paths.append(self.path)
        return original(self)

    monkeypatch.setattr(fetch_cache.PersistentFetchCache, "_read_file_text_bounded", tracked)
    out = smart3w_cache_search("python")
    assert out["success"] is True and out["result_count"] == 1
    assert read_paths and set(read_paths) == {cache}
    assert sentinel not in read_paths
    assert "secret" not in json.dumps(out, ensure_ascii=False)
    assert sentinel.read_text(encoding="utf-8") == "python sentinel secret"
    assert list(inspect.signature(smart3w_cache_search).parameters) == [
        "query", "limit", "max_snippet_chars",
    ]


def test_mcp_registration_and_boundary_wrapping(monkeypatch, tmp_path) -> None:
    import mcp_server

    assert tool_exports[:10] == [
        "smart3w_search",
        "smart3w_fetch",
        "smart3w_map",
        "smart3w_crawl",
        "smart3w_extract",
        "smart3w_job",
        "smart3w_interact",
        "smart3w_sitemap",
        "smart3w_scholar",
        "smart3w_doctor",
    ]
    assert tool_exports[-1] == "smart3w_cache_search"
    tools = asyncio.run(mcp_server.mcp.list_tools())
    by_name = {tool.name: tool for tool in tools}
    assert "smart3w_cache_search" in by_name
    props = by_name["smart3w_cache_search"].input_schema["properties"]
    assert {"query", "limit", "max_snippet_chars"} <= set(props)
    assert "query" in by_name["smart3w_search"].input_schema["properties"]
    assert "url" in by_name["smart3w_fetch"].input_schema["properties"]
    entries = {
        "a": _entry(
            "https://example.com/a",
            "Python page body for cache search",
            title="Python <script> Guide",
        )
    }
    _configure(monkeypatch, tmp_path, entries)
    direct = smart3w_cache_search("python")
    assert direct["success"] is True
    assert direct["results"][0]["snippet"] == "Python page body for cache search"
    assert direct["results"][0]["title"] == "Python <script> Guide"
    result = asyncio.run(
        mcp_server.mcp.call_tool("smart3w_cache_search", {"query": "python"})
    )
    structured = result.structured_content
    assert structured is not None and structured["success"] is True
    assert structured["result_count"] == 1 and structured["engine"] == "cache-bm25"
    row = structured["results"][0]
    assert row["url"] == "https://example.com/a"
    assert row["snippet"].startswith(
        '<untrusted-web-content source="https://example.com/a">'
    )
    assert row["snippet"].endswith("</untrusted-web-content>")
    assert "Python page body for cache search" in row["snippet"]
    assert row["title"].startswith(
        '<untrusted-web-content source="https://example.com/a">'
    )
    assert "Python <script> Guide" in row["title"]
    assert isinstance(row["score"], (int, float))
    assert "content" not in row
    assert "untrusted-web-content" in result.content[0].text
