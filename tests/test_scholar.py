"""Smart3W 学术检索专项测试：全部使用离线假上游，不访问真实 OpenAlex/Crossref。"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from smart3w_mcp_tools import scholar as scholar_mcp
from smart3w_search_providers import ProviderError
from smart3w_version import __version__

ROOT = Path(__file__).resolve().parents[1]


def _load_scholar():
    # smart3w/__init__.py 没有导出 scholar；按文件加载避免依赖包属性。
    spec = importlib.util.spec_from_file_location("smart3w_scholar_under_test", ROOT / "smart3w_scholar.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


scholar = _load_scholar()


OPENALEX_WORK: dict[str, Any] = {
    "id": "https://openalex.org/W123",
    "doi": "https://doi.org/10.1000/test",
    "display_name": "<b>Graph &amp; Learning</b>",
    "publication_year": 2024,
    "publication_date": "2024-05-01",
    "type": "article",
    "language": "en",
    "is_retracted": False,
    "authorships": [
        {
            "author": {
                "display_name": "Ada Lovelace",
                "orcid": "https://orcid.org/0000-0002-1825-0097",
                "id": "https://openalex.org/A1",
            },
            "institutions": [{"display_name": "Analytical Engine Lab", "id": "I1", "country_code": "GB"}],
            "raw_affiliation_strings": ["Must not be copied"],
        }
    ],
    "primary_location": {
        "pdf_url": "https://oa.example/paper.pdf",
        "landing_page_url": "https://publisher.example/article",
        "license": "cc-by",
        "version": "publishedVersion",
        "is_oa": True,
        "source": {"display_name": "Journal of Tests", "host_organization_name": "Test Press", "id": "S1"},
    },
    "best_oa_location": {
        "pdf_url": "https://oa.example/paper.pdf",
        "landing_page_url": "https://oa.example/record",
        "license": "cc-by",
        "version": "publishedVersion",
        "is_oa": True,
        "source": {"display_name": "OA Mirror", "host_organization_name": "OA Host"},
    },
    "open_access": {"is_oa": True, "oa_status": "gold", "oa_url": "https://oa.example/landing"},
    "cited_by_count": 12,
    "referenced_works_count": 3,
    "ids": {
        "openalex": "https://openalex.org/W123",
        "doi": "https://doi.org/10.1000/test",
        "mag": "12345",
        "pmid": "https://pubmed.ncbi.nlm.nih.gov/123",
        "pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC1",
    },
    "abstract_inverted_index": {"Graph": [0, 3], "learning": [1], "works": [2]},
    "unexpected": "DROP THIS",
}

CROSSREF_ITEM: dict[str, Any] = {
    "DOI": "10.5555/abc",
    "URL": "https://doi.org/10.5555/abc",
    "title": ["A <i>Cross</i> &amp; Ref Work", "ignored secondary title"],
    "author": [
        {
            "given": "Grace",
            "family": "Hopper",
            "affiliation": [{"name": "Navy"}],
            "ORCID": "https://orcid.org/0000-0002-1825-0097",
            "id": "x",
        },
        {"name": "Test Consortium", "affiliation": []},
    ],
    "published-online": {"date-parts": [[2021, 3, 5]]},
    "issued": {"date-parts": [[2021, 3, 4]]},
    "type": "journal-article",
    "publisher": "ACM",
    "language": "en",
    "container-title": ["Journal of Crossref", "Alternative"],
    "is-referenced-by-count": 7,
    "references-count": 2,
    "subject": ["Software", "Software", "Testing"],
    "link": [
        {"content-type": "application/xml", "URL": "https://example.org/c.xml"},
        {"content-type": "application/pdf", "URL": "https://example.org/c.pdf"},
    ],
    "resource": {"primary": {"URL": "https://example.org/c.html"}},
    "abstract": "<jats:p>Some <b>abstract</b> &amp; details</jats:p>",
    "unexpected": "DROP",
}


def _search_payload() -> dict[str, Any]:
    return {"meta": {"count": 42, "page": 1}, "results": [dict(OPENALEX_WORK)]}


def _crossref_search_payload(total: int = 42) -> dict[str, Any]:
    return {"message": {"items": [dict(CROSSREF_ITEM)], "total-results": total}}


def _provider_error(**overrides: Any) -> ProviderError:
    values: dict[str, Any] = {
        "message": "upstream body api_key=SECRET-SHOULD-NOT-LEAK",
        "status": 429,
        "retryable": True,
        "retry_after": "30",
        "provider_code": "RATE<bad>",
        "provider_message": "secret detail",
    }
    values.update(overrides)
    return ProviderError(**values)


def _assert_no_secret(payload: dict[str, Any]) -> None:
    dumped = json.dumps(payload, ensure_ascii=False)
    assert "SECRET-SHOULD-NOT-LEAK" not in dumped
    assert "secret detail" not in dumped


# ---------- 元数据规范化 ----------


def test_openalex_normalization_whitelists_and_cleans_fields():
    paper = scholar._normalize_openalex(OPENALEX_WORK, True)
    assert paper["id"] == "https://openalex.org/W123"
    assert paper["source"] == "openalex"
    assert paper["title"] == "Graph & Learning"
    assert paper["doi"] == "https://doi.org/10.1000/test"
    assert paper["url"] == "https://doi.org/10.1000/test"
    assert paper["abstract"] == "Graph learning works Graph"
    assert paper["year"] == 2024 and paper["published_at"] == "2024-05-01"
    assert paper["type"] == "article" and paper["language"] == "en" and paper["is_retracted"] is False
    assert paper["authors"] == [
        {
            "name": "Ada Lovelace",
            "orcid": "https://orcid.org/0000-0002-1825-0097",
            "institutions": ["Analytical Engine Lab"],
        }
    ]
    assert paper["authors_total"] == 1
    assert paper["venue"] == "Journal of Tests" and paper["publisher"] == "Test Press"
    assert paper["cited_by_count"] == 12 and paper["referenced_works_count"] == 3
    assert paper["open_access"] == {"is_oa": True, "oa_status": "gold", "oa_url": "https://oa.example/landing"}
    assert paper["primary_location"] == {
        "pdf_url": "https://oa.example/paper.pdf",
        "landing_page_url": "https://publisher.example/article",
        "license": "cc-by",
        "version": "publishedVersion",
        "is_oa": True,
        "venue": "Journal of Tests",
    }
    assert paper["best_oa_location"]["landing_page_url"] == "https://oa.example/record"
    assert paper["pdf_url"] == "https://oa.example/paper.pdf"
    assert paper["landing_page_url"] == "https://publisher.example/article"
    assert set(paper["ids"]) == {"openalex", "doi", "pmid", "pmcid"}
    assert "unexpected" not in paper and "raw_affiliation_strings" not in json.dumps(paper)
    assert scholar._normalize_openalex(OPENALEX_WORK, False).get("abstract") is None


def test_openalex_normalization_rejects_unsafe_urls_and_bad_types():
    raw = {
        "id": "javascript:alert(1)",
        "doi": "https://" + "user" + ":" + "pw" + "@example.org/doi",
        "display_name": 123,
        "publication_year": True,
        "authorships": "not-a-list",
        "primary_location": {"pdf_url": "file:///etc/passwd", "landing_page_url": "https://example.org/a"},
        "best_oa_location": "not-a-dict",
        "open_access": {"is_oa": "yes", "oa_url": "http://[::1"},
        "cited_by_count": -1,
        "ids": {"openalex": "javascript:x", "doi": "https://example.org/ok", "pmid": 5},
        "abstract_inverted_index": {"x": ["not-int"], "y": [True], "z": [3]},
    }
    paper = scholar._normalize_openalex(raw, True)
    assert paper["id"] == "" and paper["url"] == ""
    assert paper["title"] == "" and "year" not in paper
    assert "doi" not in paper
    assert paper["authors"] == [] and paper["authors_total"] == 0
    assert paper["primary_location"] == {"landing_page_url": "https://example.org/a"}
    assert "best_oa_location" not in paper and "pdf_url" not in paper
    assert paper["open_access"] == {"is_oa": False}
    assert "cited_by_count" not in paper and "referenced_works_count" not in paper
    assert paper["ids"] == {"doi": "https://example.org/ok"}
    assert paper["abstract"] == "z"


def test_crossref_normalization_and_dates():
    paper = scholar._normalize_crossref(CROSSREF_ITEM, True)
    assert paper["id"] == "https://doi.org/10.5555/abc"
    assert paper["source"] == "crossref"
    assert paper["title"] == "A Cross & Ref Work"
    assert paper["doi"] == "https://doi.org/10.5555/abc"
    assert paper["published_at"] == "2021-03-05"
    assert paper["authors"][0] == {
        "name": "Grace Hopper",
        "given": "Grace",
        "family": "Hopper",
        "orcid": "https://orcid.org/0000-0002-1825-0097",
        "affiliations": ["Navy"],
    }
    assert paper["authors"][1] == {"name": "Test Consortium"}
    assert paper["authors_total"] == 2
    assert paper["venue"] == "Journal of Crossref" and paper["publisher"] == "ACM"
    assert paper["cited_by_count"] == 7 and paper["referenced_works_count"] == 2
    assert paper["subjects"] == ["Software", "Testing"]
    assert paper["pdf_url"] == "https://example.org/c.pdf"
    assert paper["landing_page_url"] == "https://example.org/c.html"
    assert paper["abstract"] == "Some abstract & details"
    assert "unexpected" not in paper
    assert scholar._normalize_crossref(CROSSREF_ITEM, False).get("abstract") is None


@pytest.mark.parametrize(
    ("date_block", "expected"),
    [
        ({"date-parts": [[2020, 12, 31]]}, "2020-12-31"),
        ({"date-parts": [[2020, 12]]}, "2020-12"),
        ({"date-parts": [[2020]]}, "2020"),
        ({"date-parts": [[True, 2, 3]]}, ""),
        ({"date-parts": [[0, 2, 3]]}, ""),
        ({"date-parts": [[-5]]}, ""),
        ({"date-parts": [["2020"]]}, ""),
        ({"date-parts": []}, ""),
        ({"date-parts": "bad"}, ""),
        ("bad", ""),
    ],
)
def test_crossref_date_parsing(date_block, expected):
    item = {"issued": date_block}
    assert scholar._crossref_date(item) == expected


# ---------- 搜索请求与规范化/回退 ----------


def test_openalex_search_builds_filters_and_returns_metadata(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_request(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return None, _search_payload()

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    monkeypatch.setenv("SMART3W_OPENALEX_API_KEY", "oa-secret-value")
    out = scholar.scholar_action(
        action="search",
        query="graph learning",
        source="openalex",
        count=2,
        page=3,
        year_from=2020,
        year_to=2024,
        open_access_only=True,
        sort="cited",
        timeout=9,
    )
    assert out["success"] is True and out["source"] == "openalex" and out["action"] == "search"
    assert out["query"] == "graph learning" and out["page"] == 3 and out["count"] == 2
    assert out["returned"] == 1 and out["total_results"] == 42 and out["has_more"] is True
    assert out["results"][0]["abstract"] == "Graph learning works Graph"
    assert "oa-secret-value" not in json.dumps(out)
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "GET" and call["url"] == "https://api.openalex.org/works"
    assert call["timeout"] == 9
    assert "abstract_inverted_index" in call["params"]["select"]
    assert call["params"]["api_key"] == "oa-secret-value"
    assert (
        call["params"]["search"] == "graph learning" and call["params"]["page"] == 3 and call["params"]["per-page"] == 2
    )
    assert call["params"]["filter"] == "from_publication_date:2020-01-01,to_publication_date:2024-12-31,is_oa:true"
    assert call["params"]["sort"] == "cited_by_count:desc"
    assert call["headers"]["User-Agent"] == f"Smart3W/{__version__}"


def test_openalex_search_without_key_or_abstract_omits_params(monkeypatch):
    monkeypatch.delenv("SMART3W_OPENALEX_API_KEY", raising=False)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    seen: dict[str, Any] = {}

    def fake_request(method, url, **kwargs):
        seen.update(kwargs)
        return None, {"meta": {"count": 0}, "results": []}

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(
        action="search", query="nothing", source="openalex", include_abstract=False, sort="relevance", timeout=5
    )
    assert out["success"] is True and out["results"] == [] and out["total_results"] == 0 and out["has_more"] is False
    assert "api_key" not in seen["params"] and "filter" not in seen["params"] and "sort" not in seen["params"]
    assert "abstract_inverted_index" not in seen["params"]["select"]


def test_crossref_search_uses_offset_and_normalizes(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_request(method, url, **kwargs):
        calls.append(kwargs)
        return None, _crossref_search_payload(42)

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(
        action="search",
        query="testing",
        source="crossref",
        count=5,
        page=3,
        year_from=2020,
        year_to=2021,
        sort="newest",
        timeout=7,
    )
    assert out["success"] is True and out["source"] == "crossref" and out["returned"] == 1
    assert out["total_results"] == 42 and out["has_more"] is True
    assert out["results"][0]["abstract"] == "Some abstract & details"
    assert len(calls) == 1
    assert calls[0]["timeout"] == 7
    assert calls[0]["params"] == {
        "query": "testing",
        "rows": 5,
        "offset": 10,
        "filter": "from-pub-date:2020-01-01,until-pub-date:2021-12-31",
        "sort": "published",
        "order": "desc",
    }


def test_search_auto_falls_back_to_crossref_on_rate_limit_and_sanitizes(monkeypatch):
    calls: list[str] = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        if url.startswith(scholar.OPENALEX_API_URL):
            raise _provider_error(status=429, retry_after="30")
        return None, _crossref_search_payload(2)

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(action="search", query="fallback test", count=1, timeout=8)
    assert (
        len(calls) == 2
        and calls[0].startswith(scholar.OPENALEX_API_URL)
        and calls[1].startswith(scholar.CROSSREF_API_URL)
    )
    assert out["success"] is True and out["source"] == "crossref"
    assert out["has_more"] is True and out["total_results"] == 2
    assert len(out["source_failures"]) == 1
    failure = out["source_failures"][0]
    assert failure == {
        "source": "openalex",
        "error_code": "SCHOLAR_PROVIDER_ERROR",
        "category": "rate_limit",
        "retryable": True,
        "upstream_status": 429,
        "retry_after_seconds": 30.0,
        "provider_code": "ratebad",
    }
    _assert_no_secret(out)


def test_search_single_source_failure_and_all_sources_failure(monkeypatch):
    def always_429(*args, **kwargs):
        raise _provider_error()

    monkeypatch.setattr(scholar, "_request_json", always_429)
    one = scholar.scholar_action(action="search", query="x", source="crossref", timeout=5)
    assert one["success"] is False and one["error_code"] == "SCHOLAR_PROVIDER_ERROR" and one["source"] == "crossref"
    assert one["category"] == "rate_limit" and one["upstream_status"] == 429 and one["retry_after_seconds"] == 30.0
    assert "source_failures" not in one
    _assert_no_secret(one)
    both = scholar.scholar_action(action="search", query="x", timeout=5)
    assert both["success"] is False and both["source"] == "crossref"
    assert [f["source"] for f in both["source_failures"]] == ["openalex", "crossref"]
    _assert_no_secret(both)


def test_openalex_invalid_payload_returns_invalid_response(monkeypatch):
    monkeypatch.setattr(scholar, "_request_json", lambda *a, **k: (None, {"results": "not-a-list"}))
    out = scholar.scholar_action(action="search", query="x", source="openalex", timeout=5)
    assert (
        out["success"] is False
        and out["error_code"] == "SCHOLAR_PROVIDER_ERROR"
        and out["category"] == "invalid_response"
    )
    assert out["source"] == "openalex"


# ---------- work / citations / references ----------


def test_work_openalex_doi_and_auto_crossref_fallback(monkeypatch):
    calls: list[str] = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        if "api.openalex.org" in url:
            return None, dict(OPENALEX_WORK)
        return None, {"message": dict(CROSSREF_ITEM)}

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(action="work", identifier="https://doi.org/10.5555/abc", timeout=6)
    assert out["success"] is True and out["source"] == "openalex" and out["identifier"] == "https://doi.org/10.5555/abc"
    assert out["paper"]["title"] == "Graph & Learning"
    assert calls == ["https://api.openalex.org/works/doi:10.5555%2Fabc"]

    def fail_openalex(method, url, **kwargs):
        calls.append(url)
        if url.startswith(scholar.OPENALEX_API_URL):
            raise _provider_error()
        return None, {"message": dict(CROSSREF_ITEM)}

    calls.clear()
    monkeypatch.setattr(scholar, "_request_json", fail_openalex)
    out2 = scholar.scholar_action(action="work", identifier="10.5555/abc", timeout=6)
    assert (
        out2["success"] is True
        and out2["source"] == "crossref"
        and out2["paper"]["doi"] == "https://doi.org/10.5555/abc"
    )
    assert calls[-1] == "https://api.crossref.org/works/10.5555%2Fabc"
    assert out2["source_failures"][0]["source"] == "openalex"


def test_openalex_work_id_bypasses_crossref(monkeypatch):
    seen: list[str] = []

    def fake_request(method, url, **kwargs):
        seen.append(url)
        return None, dict(OPENALEX_WORK)

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(action="work", identifier="w123", source="auto", include_abstract=False, timeout=4)
    assert out["success"] is True and out["source"] == "openalex"
    assert seen == ["https://api.openalex.org/works/W123"]
    assert "abstract" not in out["paper"]
    rejected = scholar.scholar_action(action="work", identifier="W123", source="crossref")
    assert rejected["error_code"] == "INVALID_ARGUMENT"


def test_citations_build_filter_and_return_subject_and_has_more(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_request(method, url, **kwargs):
        calls.append({"url": url, **kwargs})
        if url.endswith("/W123"):
            raw = {k: OPENALEX_WORK[k] for k in ("id", "doi", "display_name", "publication_year")}
            raw["referenced_works"] = []
            return None, raw
        return None, {"meta": {"count": 101}, "results": [dict(OPENALEX_WORK)]}

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(
        action="citations", identifier="W123", count=2, page=4, sort="newest", include_abstract=False, timeout=11
    )
    assert out["success"] is True and out["source"] == "openalex" and out["relation"] == "cited_by"
    assert out["subject"] == {
        "id": "https://openalex.org/W123",
        "title": "Graph & Learning",
        "doi": "https://doi.org/10.1000/test",
    }
    assert out["returned"] == 1 and out["total_results"] == 101 and out["has_more"] is True
    assert len(calls) == 2
    relation = calls[1]
    assert relation["url"] == "https://api.openalex.org/works"
    assert relation["params"]["filter"] == "cites:W123"
    assert (
        relation["params"]["page"] == 4
        and relation["params"]["per-page"] == 2
        and relation["params"]["sort"] == "publication_date:desc"
    )
    assert "abstract_inverted_index" not in relation["params"]["select"]


def test_references_are_requested_in_page_batches_and_mapped_back(monkeypatch):
    calls: list[dict[str, Any]] = []
    refs = [f"https://openalex.org/W{i}" for i in range(1, 6)]

    def fake_request(method, url, **kwargs):
        calls.append({"url": url, **kwargs})
        if url.endswith("/doi:10.1000%2Ftest"):
            return None, {
                "id": "https://openalex.org/W123",
                "doi": "https://doi.org/10.1000/test",
                "display_name": "Root",
                "referenced_works": refs + ["bad", "https://openalex.org/W1"],
            }
        rows = [dict(OPENALEX_WORK, id=ref, display_name=f"Work {i}") for i, ref in enumerate(reversed(refs), start=1)]
        return None, {"results": rows}

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(
        action="references", identifier="10.1000/test", count=2, page=2, include_abstract=False, timeout=6
    )
    assert out["success"] is True and out["relation"] == "references" and out["subject"]["title"] == "Root"
    assert [p["id"] for p in out["results"]] == ["https://openalex.org/W3", "https://openalex.org/W4"]
    assert out["total_results"] == 5 and out["returned"] == 2 and out["has_more"] is True
    assert len(calls) == 2
    assert calls[1]["params"]["filter"] == "openalex_id:W3|W4"
    assert calls[1]["params"]["per-page"] == 2 and calls[1]["params"]["page"] == 1
    assert "sort" not in calls[1]["params"]


def test_references_beyond_last_page_do_not_fetch_work_batch(monkeypatch):
    calls: list[str] = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        return None, {"id": "https://openalex.org/W123", "referenced_works": ["https://openalex.org/W1"]}

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(action="references", identifier="W123", count=2, page=3, timeout=5)
    assert out["success"] is True and out["results"] == [] and out["total_results"] == 1 and out["has_more"] is False
    assert len(calls) == 1


# ---------- 开放全文 ----------


def test_fulltext_candidates_order_dedupe_and_cap():
    paper = scholar._normalize_openalex(OPENALEX_WORK, False)
    candidates = scholar._fulltext_candidates(paper)
    assert candidates == [
        ("https://oa.example/paper.pdf", "oa_pdf"),
        ("https://oa.example/landing", "oa_url"),
        ("https://oa.example/record", "oa_landing"),
    ]
    crossref_paper = scholar._normalize_crossref(CROSSREF_ITEM, False)
    assert scholar._fulltext_candidates(crossref_paper) == [
        ("https://example.org/c.pdf", "publisher_pdf"),
        ("https://example.org/c.html", "publisher_landing"),
    ]


def test_fulltext_fetches_second_candidate_after_failed_first(monkeypatch):
    fetched_calls: list[tuple[Any, ...]] = []

    def fake_request(method, url, **kwargs):
        assert url == "https://api.openalex.org/works/doi:10.1000%2Ftest"
        return None, dict(OPENALEX_WORK)

    def fake_fetcher(url, mode, timeout, content_query, max_chars, max_tokens):
        fetched_calls.append((url, mode, timeout, content_query, max_chars, max_tokens))
        if url.endswith("paper.pdf"):
            return {"success": False, "error": "抓取超时（>20s）", "error_code": "FETCH_TIMEOUT"}
        return {"success": True, "content": "Paper body", "mode": mode, "format": "html", "chars": 10}

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(
        action="fulltext",
        identifier="10.1000/test",
        fetch_mode="get",
        timeout=20,
        max_chars=500,
        content_query="results",
        max_tokens=200,
        include_abstract=False,
        fetcher=fake_fetcher,
    )
    assert fetched_calls == [
        ("https://oa.example/paper.pdf", "get", 20, "results", 500, 200),
        ("https://oa.example/landing", "get", 20, "results", 500, 200),
    ]
    assert out["success"] is True and out["action"] == "fulltext" and out["source"] == "openalex"
    assert (
        out["content"] == "Paper body"
        and out["fulltext_url"] == "https://oa.example/landing"
        and out["fulltext_kind"] == "oa_url"
    )
    assert out["paper"]["id"] == "https://openalex.org/W123" and "abstract" not in out["paper"]
    assert out["attempts"] == [
        {
            "url": "https://oa.example/paper.pdf",
            "kind": "oa_pdf",
            "success": False,
            "error_code": "FETCH_TIMEOUT",
            "error": "抓取超时（>20s）",
        },
        {"url": "https://oa.example/landing", "kind": "oa_url", "success": True},
    ]


def test_fulltext_all_candidates_fail_and_exception_is_sanitized(monkeypatch):
    monkeypatch.setattr(scholar, "_request_json", lambda *a, **k: (None, dict(OPENALEX_WORK)))
    calls: list[str] = []

    def fake_fetcher(url, *args):
        calls.append(url)
        if url.endswith("paper.pdf"):
            raise RuntimeError("SECRET stack and URL token=abc")
        return {"success": False, "error": "E" * 800, "error_code": "FETCH_FAILED"}

    out = scholar.scholar_action(action="fulltext", identifier="W123", fetcher=fake_fetcher, timeout=5)
    assert len(calls) == 3
    assert out["success"] is False and out["error_code"] == "FULLTEXT_FETCH_FAILED" and out["source"] == "openalex"
    assert out["paper"]["title"] == "Graph & Learning"
    assert out["attempts"][0] == {
        "url": "https://oa.example/paper.pdf",
        "kind": "oa_pdf",
        "success": False,
        "error_code": "FETCH_EXCEPTION",
        "error": "RuntimeError",
    }
    assert out["attempts"][1]["error_code"] == "FETCH_FAILED" and len(out["attempts"][1]["error"]) == 500
    assert "SECRET" not in json.dumps(out) and "token=abc" not in json.dumps(out)


def test_fulltext_crossref_explicit_and_no_open_access(monkeypatch):
    calls: list[str] = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        return None, {"message": dict(CROSSREF_ITEM)}

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    fetched: list[str] = []

    def ok_fetcher(url, *args):
        fetched.append(url)
        return {"success": True, "content": "Publisher text"}

    out = scholar.scholar_action(
        action="fulltext", source="crossref", identifier="10.5555/abc", fetcher=ok_fetcher, timeout=5
    )
    assert calls == ["https://api.crossref.org/works/10.5555%2Fabc"]
    assert fetched == ["https://example.org/c.pdf"]
    assert out["success"] is True and out["source"] == "crossref" and out["fulltext_kind"] == "publisher_pdf"
    assert out["content"] == "Publisher text" and out["attempts"] == [
        {"url": "https://example.org/c.pdf", "kind": "publisher_pdf", "success": True}
    ]

    no_access = {
        "id": "https://openalex.org/W9",
        "display_name": "Closed work",
        "open_access": {"is_oa": False},
        "referenced_works": [],
    }
    monkeypatch.setattr(scholar, "_request_json", lambda *a, **k: (None, no_access))
    fetched.clear()
    out2 = scholar.scholar_action(action="fulltext", identifier="W9", fetcher=ok_fetcher, timeout=5)
    assert (
        out2["success"] is False and out2["error_code"] == "NO_OPEN_ACCESS" and out2["attempts"] == [] and fetched == []
    )
    assert out2["paper"]["title"] == "Closed work"


def test_fulltext_auto_does_not_fall_back_to_crossref_paywalled_metadata(monkeypatch):
    calls: list[str] = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        raise _provider_error(status=503, retryable=True)

    monkeypatch.setattr(scholar, "_request_json", fake_request)
    out = scholar.scholar_action(
        action="fulltext", identifier="10.5555/abc", fetcher=lambda *a: {"success": True}, timeout=5
    )
    assert out["success"] is False and out["source"] == "openalex" and out["error_code"] == "SCHOLAR_PROVIDER_ERROR"
    assert len(calls) == 1 and calls[0].startswith(scholar.OPENALEX_API_URL)


# ---------- 参数校验 ----------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"action": "bogus"},
        {"action": "search", "query": ""},
        {"action": "search", "query": "x" * 501},
        {"action": "search", "query": 123},
        {"action": "search", "query": "x", "source": "scholar"},
        {"action": "search", "query": "x", "sort": "oldest"},
        {"action": "search", "query": "x", "count": 0},
        {"action": "search", "query": "x", "count": 26},
        {"action": "search", "query": "x", "count": True},
        {"action": "search", "query": "x", "count": "5"},
        {"action": "search", "query": "x", "page": 0},
        {"action": "search", "query": "x", "page": 51},
        {"action": "search", "query": "x", "page": True},
        {"action": "search", "query": "x", "timeout": 0},
        {"action": "search", "query": "x", "timeout": 121},
        {"action": "search", "query": "x", "timeout": True},
        {"action": "search", "query": "x", "max_chars": -1},
        {"action": "search", "query": "x", "max_chars": 200001},
        {"action": "search", "query": "x", "max_tokens": -1},
        {"action": "search", "query": "x", "max_tokens": 200001},
        {"action": "search", "query": "x", "include_abstract": "yes"},
        {"action": "search", "query": "x", "open_access_only": 1},
        {"action": "search", "query": "x", "fetch_mode": "fast"},
        {"action": "search", "query": "x", "content_query": "q" * 501},
        {"action": "search", "query": "x", "year_from": 2024, "year_to": 2020},
        {"action": "search", "query": "x", "year_from": 999},
        {"action": "search", "query": "x", "year_to": 10000},
        {"action": "search", "query": "x", "year_from": True},
        {"action": "work", "identifier": ""},
        {"action": "work", "identifier": "W123", "source": "crossref"},
        {"action": "work", "identifier": "not-an-id"},
        {"action": "citations", "identifier": "W123", "source": "crossref"},
        {"action": "work", "identifier": "W123", "source": "crossref", "open_access_only": True},
        {"action": "search", "query": "x", "source": "crossref", "open_access_only": True},
        {"action": "work", "identifier": 123},
        {"action": "search", "query": "x", "source": 5},
        {"action": None},
    ],
)
def test_invalid_arguments_are_rejected_before_network(kwargs, monkeypatch):
    calls: list[Any] = []
    monkeypatch.setattr(scholar, "_request_json", lambda *a, **k: calls.append(a))
    out = scholar.scholar_action(**kwargs)
    assert out["success"] is False and out["error_code"] == "INVALID_ARGUMENT" and calls == []
    assert out["action"] == (kwargs.get("action") if isinstance(kwargs.get("action"), str) else "")


def test_fulltext_without_fetcher_after_validation():
    out = scholar.scholar_action(action="fulltext", identifier="W123")
    assert out == {
        "success": False,
        "action": "fulltext",
        "error": "当前调用未提供网页抓取器",
        "error_code": "FETCH_UNAVAILABLE",
    }
    bad = scholar.scholar_action(action="fulltext", identifier="not-valid", fetcher=lambda *a: {})
    assert bad["error_code"] == "INVALID_ARGUMENT"


def test_has_more_handles_unknown_total():
    assert scholar._has_more(None, 1, 10, 10) is True
    assert scholar._has_more(None, 1, 10, 9) is False
    assert scholar._has_more(20, 2, 10, 0) is False
    assert scholar._has_more(21, 2, 10, 1) is True
    assert scholar._has_more(0, 1, 10, 0) is False


# ---------- MCP wrapper / CLI 接线 ----------


def test_mcp_wrapper_delegates_and_routes_fulltext_through_safe_fetch(monkeypatch):
    captured: dict[str, Any] = {}
    fetch_seen: dict[str, Any] = {}

    def fake_fetch(url, **kwargs):
        fetch_seen.update({"url": url, **kwargs})
        return {"success": True, "mode": kwargs["mode"], "content": "safe body"}

    def fake_action(**kwargs):
        captured.update(kwargs)
        result = kwargs["fetcher"](
            "https://example.org/paper.pdf",
            kwargs["fetch_mode"],
            kwargs["timeout"],
            kwargs["content_query"],
            kwargs["max_chars"],
            kwargs["max_tokens"],
        )
        return {"success": True, "fetched": result}

    monkeypatch.setattr(scholar_mcp, "smart3w_fetch", fake_fetch)
    monkeypatch.setattr(scholar_mcp, "scholar_action", fake_action)
    out = scholar_mcp.smart3w_scholar(
        action="fulltext",
        identifier="W123",
        source="openalex",
        count=3,
        page=2,
        year_from=2020,
        year_to=2024,
        open_access_only=True,
        sort="newest",
        include_abstract=False,
        fetch_mode="get",
        timeout=15,
        max_chars=1234,
        content_query="methods",
        max_tokens=222,
    )
    assert out["success"] is True and out["fetched"]["content"] == "safe body"
    assert captured["action"] == "fulltext" and captured["identifier"] == "W123" and captured["source"] == "openalex"
    assert (
        captured["count"] == 3
        and captured["page"] == 2
        and captured["year_from"] == 2020
        and captured["year_to"] == 2024
    )
    assert (
        captured["open_access_only"] is True and captured["sort"] == "newest" and captured["include_abstract"] is False
    )
    assert (
        captured["fetch_mode"] == "get"
        and captured["timeout"] == 15
        and captured["max_chars"] == 1234
        and captured["content_query"] == "methods"
        and captured["max_tokens"] == 222
    )
    assert fetch_seen == {
        "url": "https://example.org/paper.pdf",
        "mode": "get",
        "compress": True,
        "timeout": 15,
        "max_length": 1234,
        "start_index": 0,
        "use_cache": True,
        "respect_robots": None,
        "max_age_seconds": -1,
        "query": "methods",
        "max_tokens": 222,
    }


def test_cli_version_and_validation_without_network():
    script = str(ROOT / "scripts" / "smart3w_scholar.py")
    version = subprocess.run(
        [sys.executable, script, "--version"], capture_output=True, text=True, encoding="utf-8", timeout=30
    )
    assert version.returncode == 0 and version.stdout.strip() == f"smart3w-scholar {__version__}"
    missing = subprocess.run(
        [sys.executable, script, "search"], capture_output=True, text=True, encoding="utf-8", timeout=30
    )
    assert missing.returncode == 1
    payload = json.loads(missing.stdout)
    assert payload["success"] is False and payload["error_code"] == "INVALID_ARGUMENT" and "1-500" in payload["error"]
    bad = subprocess.run(
        [sys.executable, script, "search", "x", "--timeout", "0"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert bad.returncode == 1 and json.loads(bad.stdout)["error_code"] == "INVALID_ARGUMENT"
    usage = subprocess.run(
        [sys.executable, script, "bogus"], capture_output=True, text=True, encoding="utf-8", timeout=30
    )
    assert usage.returncode == 2


def test_fetch_sh_routes_scholar_to_cli():
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash unavailable")
    import os

    env = dict(os.environ)
    env["SMART3W_PYTHON"] = sys.executable
    try:
        proc = subprocess.run(
            [bash, "scripts/fetch.sh", "scholar", "--version"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
    except OSError as exc:
        pytest.skip(f"bash not executable: {exc}")
    if proc.returncode != 0 and ("WSL" in proc.stderr or "Linux" in proc.stderr or proc.returncode == 127):
        pytest.skip("bash is a non-functional WSL stub on this machine")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"smart3w-scholar {__version__}"


def test_mcp_server_exposes_eleven_tools_including_scholar():
    import anyio

    import mcp_server

    async def collect():
        return await mcp_server.mcp.list_tools()

    tools = anyio.run(collect)
    names = [tool.name for tool in tools]
    assert len(tools) == 11 and "smart3w_scholar" in names and "smart3w_cache_search" in names
    target = next(tool for tool in tools if tool.name == "smart3w_scholar")
    schema = target.input_schema
    assert set(schema["properties"]) == {
        "action",
        "query",
        "identifier",
        "source",
        "count",
        "page",
        "year_from",
        "year_to",
        "open_access_only",
        "sort",
        "include_abstract",
        "fetch_mode",
        "timeout",
        "max_chars",
        "content_query",
        "max_tokens",
    }
    assert schema.get("required", []) == []
    assert schema["properties"]["action"]["default"] == "search"
