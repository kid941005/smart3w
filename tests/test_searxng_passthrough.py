"""SearXNG 透传增强：字段白名单、原始对象开关、翻页元信息与合并。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import smart3w_utils as su  # noqa: E402

import smart3w_core as core  # noqa: E402
import smart3w_rank as rank_mod  # noqa: E402


class _FakeResp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self, size=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _sample_results():
    return [
        {
            "title": "General result",
            "url": "https://example.com/general",
            "content": "General snippet",
            "engine": "duckduckgo",
            "engines": ["google", "duckduckgo"],
            "positions": [2, 1],
            "score": 2.4,
            "category": "general",
            "publishedDate": "not-a-date",
            "author": "Alice",
            "source": "Example News",
            "metadata": "should not leak",
            "parsed_url": ["https", "example.com", "/general", "", "", ""],
            "priority": "",
            "template": "default.html",
        },
        {
            "title": "Image result",
            "url": "https://example.com/image",
            "content": "Image snippet",
            "engine": "bing images",
            "engines": ["bing images"],
            "positions": [1],
            "score": 1.0,
            "category": "images",
            "img_src": "https://cdn.example.com/full.png",
            "thumbnail_src": "https://cdn.example.com/thumb.png",
            "resolution": "800x600",
            "img_format": "png",
            "source": "Pixabay",
            "author": "Bob",
            "thumbnail": "should not leak",
            "iframe_src": "should not leak",
            "length": 123,
            "views": "999",
        },
        {
            "title": "Science result",
            "url": "https://example.com/science",
            "content": "Science snippet",
            "engine": "crossref",
            "engines": ["crossref"],
            "positions": [2],
            "score": 1.0,
            "category": "science",
            "doi": "10.1000/example",
            "pdf_url": "https://example.com/paper.pdf",
            "html_url": "https://example.com/paper.html",
            "journal": "Example Journal",
            "publisher": "Example Press",
            "authors": ["A. Author", "B. Author"],
            "date_of_publication": "2024-01-02",
            "issn": "1234-5678",
            "isbn": "",
            "publishedDate": "2024-01-02T03:04:05Z",
        },
        {
            "title": "IT result",
            "url": "https://example.com/package",
            "content": "Package snippet",
            "engine": "pypi",
            "engines": ["pypi"],
            "positions": [3],
            "score": 1.0,
            "category": "it",
            "package_name": "example-pkg",
            "homepage": "https://example.com/pkg",
            "source_code_url": "https://example.com/pkg/src",
            "license_name": "MIT",
            "license_url": "https://example.com/license",
            "maintainer": "Jane",
            "tags": ["cli", "tools"],
            "popularity": 42,
            "metadata": "should not leak",
        },
    ]


def test_search_passes_through_result_fields_and_whitelists_extra(monkeypatch):
    payload = {"results": _sample_results()}
    monkeypatch.setattr(core, "_open_search", lambda req, **kw: _FakeResp(payload))

    out = core.search_web("python", 5, "https://a.example", provider="searxng")

    assert out["success"] is True
    assert out["result_count"] == 4
    assert out["pages_fetched"] == 1
    assert out["has_more"] is False
    assert "total_results" not in out
    rows = {row["url"]: row for row in out["results"]}

    general = rows["https://example.com/general"]
    assert general["category"] == "general"
    assert general["engine"] == "duckduckgo"
    assert general["engine_positions"] == {"google": 2, "duckduckgo": 1}
    assert general["positions"] == [2, 1]
    assert general["published_raw"] == "not-a-date"
    assert "published_at" not in general
    assert general["extra"] == {"author": "Alice", "source": "Example News"}
    assert "raw" not in general
    for ignored in ("metadata", "parsed_url", "priority", "template", "img_src", "doi"):
        assert ignored not in general

    image = rows["https://example.com/image"]
    assert image["category"] == "images"
    assert image["extra"] == {
        "img_src": "https://cdn.example.com/full.png",
        "thumbnail_src": "https://cdn.example.com/thumb.png",
        "resolution": "800x600",
        "img_format": "png",
        "source": "Pixabay",
        "author": "Bob",
    }
    for ignored in ("thumbnail", "iframe_src", "length", "views"):
        assert ignored not in image

    science = rows["https://example.com/science"]
    assert science["category"] == "science"
    assert science["published_at"] == "2024-01-02T03:04:05Z"
    assert science["published_at_source"] == "searxng"
    assert "published_raw" not in science
    assert science["extra"] == {
        "doi": "10.1000/example",
        "pdf_url": "https://example.com/paper.pdf",
        "html_url": "https://example.com/paper.html",
        "journal": "Example Journal",
        "publisher": "Example Press",
        "authors": ["A. Author", "B. Author"],
        "date_of_publication": "2024-01-02",
        "issn": "1234-5678",
    }

    package = rows["https://example.com/package"]
    assert package["category"] == "it"
    assert package["extra"] == {
        "package_name": "example-pkg",
        "homepage": "https://example.com/pkg",
        "source_code_url": "https://example.com/pkg/src",
        "license_name": "MIT",
        "license_url": "https://example.com/license",
        "maintainer": "Jane",
        "tags": ["cli", "tools"],
        "popularity": 42,
    }


def test_search_include_raw_is_opt_in_and_preserves_upstream_object(monkeypatch):
    raw_rows = _sample_results()[:1]
    monkeypatch.setattr(core, "_open_search", lambda req, **kw: _FakeResp({"results": raw_rows}))

    plain = core.search_web("plain", 1, "https://a.example", provider="searxng")
    raw = core.search_web("raw", 1, "https://a.example", provider="searxng", include_raw=True)

    assert "raw" not in plain["results"][0]
    assert raw["results"][0]["raw"] == raw_rows[0]
    assert raw["results"][0]["raw"]["metadata"] == "should not leak"
    assert "metadata" not in raw["results"][0]
    assert "parsed_url" not in raw["results"][0]
    assert core.search_web("q", 1, include_raw="yes")["success"] is False
    assert core._search_searxng("q", 1, "https://a.example", include_raw=1)["success"] is False


def test_pagination_metadata_reports_total_and_has_more(monkeypatch):
    def fake_open(req, **kw):
        page = 2 if "pageno=2" in req.full_url else 1
        if page == 1:
            rows = [
                {"title": "a", "url": "https://example.com/a", "content": "a"},
                {"title": "b", "url": "https://example.com/b", "content": "b"},
            ]
        else:
            rows = [{"title": f"t{i}", "url": f"https://example.com/{i}", "content": "c"} for i in range(3)]
        return _FakeResp({"results": rows, "number_of_results": "7"})

    monkeypatch.delenv("SMART3W_SEARXNG_PAGE_SIZE", raising=False)
    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core.search_web("q", 5, "https://a.example", provider="searxng")

    assert out["success"] is True
    assert out["pages_fetched"] == 2
    assert out["result_count"] == 5
    assert out["total_results"] == 7
    assert out["has_more"] is True


def test_pagination_metadata_without_total_uses_last_page(monkeypatch):
    def fake_open(req, **kw):
        page = 2 if "pageno=2" in req.full_url else 1
        start = 0 if page == 1 else 2
        rows = [{"title": f"t{start + i}", "url": f"https://example.com/{start + i}", "content": "c"} for i in range(2)]
        return _FakeResp({"results": rows})

    monkeypatch.delenv("SMART3W_SEARXNG_PAGE_SIZE", raising=False)
    monkeypatch.setattr(core, "_open_search", fake_open)
    out = core.search_web("q", 2, "https://a.example", provider="searxng")

    assert out["result_count"] == 2
    assert out["pages_fetched"] == 1
    assert out["has_more"] is False
    assert "total_results" not in out


def test_answer_only_response_is_success(monkeypatch):
    payload = {
        "results": [],
        "answers": ["42"],
        "infoboxes": [{"infobox": "Example"}],
        "suggestions": ["meaning of life"],
    }
    monkeypatch.setattr(core, "_open_search", lambda req, **kw: _FakeResp(payload))

    out = core.search_web("meaning of life", 5, "https://a.example", provider="searxng")

    assert out["success"] is True
    assert out["results"] == []
    assert out["result_count"] == 0
    assert out["answers"] == ["42"]
    assert out["infoboxes"] == [{"infobox": "Example"}]
    assert out["suggestions"] == ["meaning of life"]
    assert out["pages_fetched"] == 1
    assert out["has_more"] is False


def test_dedupe_merge_keeps_passthrough_fields():
    target = {
        "url": "https://example.com/a",
        "title": "Old title",
        "snippet": "same snippet",
        "rerank_score": 1.0,
        "engines": ["bing"],
        "category": "general",
        "engine": "bing",
        "extra": {"author": "Alice", "source": "First"},
        "engine_positions": {"bing": 3},
        "published_raw": "yesterday",
        "raw": {"title": "Old title"},
    }
    extra = {
        "url": "https://example.com/a",
        "title": "New title",
        "snippet": "same snippet",
        "rerank_score": 2.0,
        "engines": ["google", "bing"],
        "category": "news",
        "engine": "google",
        "extra": {"source": "Second", "doi": "10.1000/x"},
        "engine_positions": {"google": 1, "bing": 2},
        "published_at": "2024-01-02T03:04:05Z",
        "published_at_source": "searxng",
        "raw": {"title": "New title"},
    }

    rank_mod._merge_duplicate(target, extra)

    assert target["title"] == "New title"
    assert target["category"] == "news"
    assert target["engine"] == "google"
    assert target["engines"] == ["bing", "google"]
    assert target["extra"] == {"author": "Alice", "source": "First", "doi": "10.1000/x"}
    assert target["engine_positions"] == {"bing": 2, "google": 1}
    assert target["published_at"] == "2024-01-02T03:04:05Z"
    assert "published_raw" not in target
    assert target["raw"] == {"title": "New title"}
    assert extra["extra"] == {"source": "Second", "doi": "10.1000/x"}


def test_dedupe_merge_prefers_existing_metadata_when_target_stays_canonical():
    target = {
        "url": "https://example.com/a",
        "title": "Canonical",
        "snippet": "same snippet",
        "rerank_score": 2.0,
        "engines": ["bing"],
        "category": "general",
        "engine": "bing",
        "extra": {"author": "Alice"},
        "engine_positions": {"bing": 1},
    }
    extra = {
        "url": "https://example.com/a",
        "title": "Duplicate",
        "snippet": "same snippet",
        "rerank_score": 1.0,
        "engines": ["google"],
        "category": "news",
        "engine": "google",
        "extra": {"author": "Other", "source": "Second"},
        "engine_positions": {"google": 2},
        "raw": {"title": "Duplicate"},
        "published_raw": "yesterday",
    }

    rank_mod._merge_duplicate(target, extra)

    assert target["title"] == "Canonical"
    assert target["category"] == "general"
    assert target["engine"] == "bing"
    assert target["extra"] == {"author": "Alice", "source": "Second"}
    assert target["engine_positions"] == {"bing": 1, "google": 2}
    assert "raw" not in target
    assert target["published_raw"] == "yesterday"


def test_mcp_search_forwards_include_raw_and_isolates_cache(monkeypatch):
    import mcp_server

    calls = []

    def fake_search(*args, **kwargs):
        calls.append(kwargs.get("include_raw"))
        return {
            "success": True,
            "query": "cache-raw-key",
            "results": [{"title": "t", "url": "https://example.com/a", "snippet": "s"}],
            "result_count": 1,
            "pages_fetched": 1,
            "has_more": False,
        }

    monkeypatch.setattr(mcp_server, "search_web", fake_search)
    plain = mcp_server.smart3w_search("cache-raw-key", 1, response_mode="full")
    raw = mcp_server.smart3w_search("cache-raw-key", 1, include_raw=True, response_mode="full")
    assert calls == [False, True]
    assert raw.get("cached") is not True
    assert plain["pages_fetched"] == 1  # 成功路径的翻页元信息原样返回
    assert mcp_server.smart3w_search("cache-raw-key", 1, response_mode="full")["cached"] is True
    assert mcp_server.smart3w_search("cache-raw-key", 1, include_raw=True, response_mode="full")["cached"] is True
    assert calls == [False, True]
    assert mcp_server.smart3w_search("q", 1, include_raw="yes")["error_code"] == "INVALID_ARGUMENT"


def test_cli_search_include_raw_flag_emits_raw(capsys, monkeypatch):
    payload = {"results": _sample_results()[:1]}
    monkeypatch.setattr(core, "_open_search", lambda req, **kw: _FakeResp(payload))

    with pytest.raises(SystemExit) as exc:
        su.main(["search", "q", "1", "https://a.example", "--include-raw"])

    assert exc.value.code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["success"] is True
    assert data["results"][0]["raw"] == _sample_results()[0]
    assert data["pages_fetched"] == 1
    assert data["has_more"] is False
