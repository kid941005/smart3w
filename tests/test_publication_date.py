"""发布时间提取与传播测试（无真实网络依赖）。"""

import json
from pathlib import Path

import mcp_server
import smart3w_core
from smart3w_dates import extract_page_metadata, normalize_published_at


def test_normalize_published_at_common_formats():
    assert normalize_published_at("2024-01-02T03:04:05Z") == "2024-01-02T03:04:05Z"
    assert normalize_published_at("2024-01-02T03:04:05+08:00") == "2024-01-02T03:04:05+08:00"
    assert normalize_published_at("Tue, 02 Jan 2024 03:04:05 GMT") == "2024-01-02T03:04:05Z"
    assert normalize_published_at("2024年1月2日") == "2024-01-02"
    assert normalize_published_at("2024年1月2日 10:30") == "2024-01-02T10:30:00"
    assert normalize_published_at("2024/01/02") == "2024-01-02"
    assert normalize_published_at(1704164645) == "2024-01-02T03:04:05Z"
    assert normalize_published_at("") is None
    assert normalize_published_at("not-a-date") is None


def test_extract_page_metadata_prefers_explicit_meta():
    html = """\n<html><head>
    <meta property="article:published_time" content="2024-01-02T03:04:05Z">
    <script type="application/ld+json">{"datePublished": "2023-01-01T00:00:00Z"}</script>
    </head><body></body></html>"""
    meta = extract_page_metadata(html, "https://example.com/a")
    assert meta["published_at"] == "2024-01-02T03:04:05Z"
    assert meta["published_at_source"] == "meta:article:published_time"
    assert meta["published_from_url"] == "https://example.com/a"


def test_extract_page_metadata_prefers_date_published_over_date_created():
    html = """
<html><head><script type="application/ld+json">
    {"dateCreated": "2023-01-01T00:00:00Z", "datePublished": "2024-01-02T03:04:05Z"}
    </script></head><body></body></html>"""
    meta = extract_page_metadata(html)
    assert meta["published_at"] == "2024-01-02T03:04:05Z"


def test_extract_page_metadata_from_json_ld_graph():
    html = """\n<html><head><script type="application/ld+json">
    {"@graph": [{"@type": "WebPage"}, {"@type": "NewsArticle", "datePublished": "2024-02-03T04:05:06Z"}]}
    </script></head><body></body></html>"""
    meta = extract_page_metadata(html)
    assert meta["published_at"] == "2024-02-03T04:05:06Z"
    assert meta["published_at_source"] == "jsonld:datePublished"


def test_extract_page_metadata_from_time_element():
    html = """\n<html><body><article><time itemprop="datePublished" datetime="2024-03-04">x</time></article></body></html>"""
    meta = extract_page_metadata(html)
    assert meta == {"published_at": "2024-03-04", "published_at_source": "time"}


def test_extract_page_metadata_returns_empty_without_declaration():
    assert extract_page_metadata("<html><body><p>hello</p></body></html>") == {}


def test_merge_results_keeps_searxng_published_date():
    merged = {}
    smart3w_core._merge_results(
        merged,
        [{"url": "https://example.com/a", "title": "A", "publishedDate": "2024-01-02T03:04:05Z"}],
    )
    assert merged["https://example.com/a"]["published_at"] == "2024-01-02T03:04:05Z"
    assert merged["https://example.com/a"]["published_at_source"] == "searxng"


def test_do_fetch_file_propagates_page_meta_and_cleans_sidecars(monkeypatch):
    captured = {}

    def fake_run(args, timeout=mcp_server.DEFAULT_TIMEOUT, respect_robots=None, cancel_event=None):
        out_path = args[2]
        effective_path = args[args.index("--effective-url") + 1]
        meta_path = args[args.index("--meta-out") + 1]
        Path(out_path).write_text("body", encoding="utf-8")
        Path(effective_path).write_text("https://example.com/article", encoding="utf-8")
        Path(meta_path).write_text(
            json.dumps(
                {
                    "published_at": "2024-01-02T03:04:05Z",
                    "published_at_source": "meta:article:published_time",
                }
            ),
            encoding="utf-8",
        )
        captured["paths"] = (out_path, effective_path, meta_path)
        return "方法: python-http\n"

    monkeypatch.setattr(mcp_server, "_run_fetch", fake_run)
    monkeypatch.setattr(mcp_server, "ssrf_blocked", lambda url: None)
    result = mcp_server._do_fetch_file(
        "https://example.com/article", "get", True, 10, respect_robots=False
    )
    assert result["published_at"] == "2024-01-02T03:04:05Z"
    assert result["published_at_source"] == "meta:article:published_time"
    for path in captured["paths"]:
        assert not Path(path).exists()


def test_search_read_top_propagates_published_at(monkeypatch):
    monkeypatch.setattr(
        mcp_server,
        "search_web",
        lambda *args, **kwargs: {
            "success": True,
            "results": [{"title": "A", "url": "https://example.com/a", "snippet": ""}],
        },
    )
    monkeypatch.setattr(
        mcp_server,
        "_run_fetch_file",
        lambda *args, **kwargs: {
            "success": True,
            "content": "body",
            "published_at": "2024-01-02T03:04:05Z",
            "published_at_source": "meta:article:published_time",
        },
    )
    result = mcp_server.smart3w_search("query", read_top=1)
    assert result["results"][0]["published_at"] == "2024-01-02T03:04:05Z"
