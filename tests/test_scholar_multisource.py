"""Smart3W 学术多源检索专项测试：全部离线 mock 网络，不访问真实 OpenAlex/Crossref/arXiv/Europe PMC。"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from smart3w_search_providers import ProviderError

ROOT = Path(__file__).resolve().parents[1]


def _load_scholar():
    spec = importlib.util.spec_from_file_location("smart3w_scholar_multisource_under_test", ROOT / "smart3w_scholar.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


scholar = _load_scholar()


@pytest.fixture(autouse=True)
def _isolate_scholar_state():
    scholar.reset_scholar_state()
    yield
    scholar.reset_scholar_state()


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


ARXIV_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <opensearch:totalResults>42</opensearch:totalResults>
  <entry>
    <id>http://arxiv.org/abs/2301.12345v2</id>
    <updated>2023-01-16T00:00:00Z</updated>
    <published>2023-01-15T12:00:00Z</published>
    <title>Graph &amp; Learning
      on Graphs</title>
    <summary>  We study graph learning.
      Second line.</summary>
    <author><name>Ada Lovelace</name></author>
    <author><name>Alan Turing</name></author>
    <arxiv:comment>12 pages</arxiv:comment>
    <arxiv:journal_ref>Journal of Graphs 2024</arxiv:journal_ref>
    <arxiv:doi>10.1000/arxiv</arxiv:doi>
    <link href="http://arxiv.org/abs/2301.12345v2" rel="alternate" type="text/html"/>
    <link href="http://arxiv.org/pdf/2301.12345v2" rel="related" type="application/pdf" title="pdf"/>
    <arxiv:primary_category term="cs.LG"/>
    <category term="cs.LG" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.AI" scheme="http://arxiv.org/schemas/atom"/>
  </entry>
</feed>
"""


def _epmc_item(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": "12345678",
        "source": "MED",
        "pmid": "12345678",
        "pmcid": "PMC7654321",
        "doi": "10.1000/epmc",
        "title": "Cancer &amp; Immunotherapy: <i>A Trial</i>",
        "authorList": {
            "author": [
                {"fullName": "Ada Lovelace", "firstName": "Ada", "lastName": "Lovelace"},
                {"fullName": "Alan Turing", "firstName": "Alan", "lastName": "Turing"},
            ]
        },
        "journalInfo": {
            "yearOfPublication": 2024,
            "monthOfPublication": 3,
            "dayOfPublication": 2,
            "journal": {"title": "Journal of Tests"},
        },
        "pubYear": "2024",
        "firstPublicationDate": "2024-03-02",
        "isOpenAccess": "Y",
        "inEPMC": "Y",
        "inPMC": "Y",
        "isRetracted": "N",
        "citedByCount": 17,
        "language": "eng",
        "pubTypeList": {"pubType": ["research-article", "Journal Article"]},
        "keywordList": {"keyword": ["graph", "learning", "graph"]},
        "abstractText": "<h4>Background</h4><p>Graph &amp; learning works.</p>",
        "fullTextUrlList": {
            "fullTextUrl": [
                {
                    "availability": "Open access",
                    "availabilityCode": "OA",
                    "documentStyle": "html",
                    "site": "Europe_PMC",
                    "url": "https://europepmc.org/articles/PMC7654321",
                },
                {
                    "availability": "Open access",
                    "availabilityCode": "OA",
                    "documentStyle": "pdf",
                    "site": "Europe_PMC",
                    "url": "https://europepmc.org/articles/PMC7654321?pdf=render",
                },
                {
                    "availability": "Open access",
                    "availabilityCode": "OA",
                    "documentStyle": "xml",
                    "site": "Europe_PMC",
                    "url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML",
                },
            ]
        },
    }
    item.update(overrides)
    return item


def _openalex_work(**overrides: Any) -> dict[str, Any]:
    work: dict[str, Any] = {
        "id": "https://openalex.org/W123",
        "doi": "https://doi.org/10.1000/shared",
        "display_name": "Cancer Immunotherapy Trial",
        "publication_year": 2024,
        "publication_date": "2024-03-02",
        "type": "article",
        "language": "en",
        "is_retracted": False,
        "authorships": [
            {
                "author": {"display_name": "Ada Lovelace", "orcid": "https://orcid.org/0000-0002-1825-0097"},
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
        "ids": {
            "openalex": "https://openalex.org/W123",
            "doi": "https://doi.org/10.1000/shared",
            "pmid": "https://pubmed.ncbi.nlm.nih.gov/12345678",
        },
        "cited_by_count": 9,
        "referenced_works_count": 3,
    }
    work.update(overrides)
    return work


def _crossref_item(**overrides: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "DOI": "10.1000/shared",
        "title": ["Cancer Immunotherapy Trial"],
        "published": {"date-parts": [[2024, 3, 2]]},
        "author": [{"family": "Lovelace", "given": "Ada"}],
        "container-title": ["Journal of Tests"],
        "is-referenced-by-count": 5,
        "references-count": 2,
        "link": [{"URL": "https://publisher.example/shared.pdf", "content-type": "application/pdf"}],
        "resource": {"primary": {"URL": "https://publisher.example/shared"}},
    }
    item.update(overrides)
    return item


JATS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE article PUBLIC "-//NLM//DTD JATS (Z39.96) Journal Archiving and Interchange DTD v1.2 20190208//EN" "JATS-archivearticle1.dtd">
<article xmlns="http://jats.nlm.nih.gov/ns/archiving/1.2/">
  <front>
    <journal-meta><journal-title-group><journal-title>Journal of Tests</journal-title></journal-title-group></journal-meta>
    <article-meta>
      <title-group><article-title>Deep Learning for Tests</article-title></title-group>
      <author-notes><fn>Secret author note</fn></author-notes>
    </article-meta>
  </front>
  <body>
    <sec><title>Introduction</title><p>Main body text with <italic>emphasis</italic> and <xref ref-type="bibr" rid="ref1">citation 1</xref>.</p></sec>
    <sec><title>Methods</title><p>Method details.</p></sec>
  </body>
  <back>
    <ack><p>Acknowledgements should be removed.</p></ack>
    <ref-list><title>References</title><ref id="ref1"><mixed-citation>Smith J. A reference that must be dropped.</mixed-citation></ref></ref-list>
    <app-group><app><p>Appendix should be dropped.</p></app></app-group>
  </back>
</article>
"""


def test_identifier_kind_supports_arxiv_europepmc_doi_and_openalex():
    for identifier in (
        "2301.12345",
        "2301.12345v2",
        "arXiv:2301.12345v2",
        "https://arxiv.org/abs/2301.12345",
        "https://arxiv.org/pdf/2301.12345v1.pdf",
        "cs/1234567",
        "cs/1234567v2",
        "hep-th/9901001",
    ):
        assert scholar._identifier_kind(identifier) == "arxiv", identifier
    assert scholar._bare_arxiv("arXiv:2301.12345v2") == "2301.12345"
    assert scholar._bare_arxiv("cs/1234567v1") == "cs/1234567"
    assert scholar._bare_arxiv("hep-th/9901001") == "hep-th/9901001"

    for identifier in (
        "PMC7654321",
        "PMCID:PMC7654321",
        "PMID:12345678",
        "EXT_ID:12345678",
        "MED/12345678",
        "europepmc:12345678",
        "12345678",
    ):
        assert scholar._identifier_kind(identifier) == "europepmc", identifier
    assert scholar._europepmc_identifier("PMCID:PMC7654321") == ("pmcid", "PMC7654321")
    assert scholar._europepmc_identifier("PMID:12345678") == ("pmid", "12345678")
    assert scholar._europepmc_identifier("MED/12345678") == ("pmid", "12345678")

    assert scholar._identifier_kind("10.1000/test") == "doi"
    assert scholar._identifier_kind("https://doi.org/10.1000/test") == "doi"
    assert scholar._identifier_kind("https://openalex.org/W123") == "openalex"
    assert scholar._identifier_kind("W123") == "openalex"
    assert scholar._identifier_kind("not-an-identifier") == ""


def test_parse_arxiv_feed_normalizes_metadata_and_search_params(monkeypatch):
    results, total = scholar._parse_arxiv_feed(ARXIV_XML, True)
    assert total == 42
    assert len(results) == 1
    paper = results[0]
    assert paper["source"] == "arxiv"
    assert paper["arxiv_id"] == "2301.12345"
    assert paper["title"] == "Graph & Learning on Graphs"
    assert paper["abstract"] == "We study graph learning. Second line."
    assert paper["year"] == 2023
    assert paper["published_at"] == "2023-01-15"
    assert paper["url"] == "https://arxiv.org/abs/2301.12345v2"
    assert paper["landing_page_url"] == "https://arxiv.org/abs/2301.12345v2"
    assert paper["pdf_url"] == "http://arxiv.org/pdf/2301.12345v2"
    assert paper["authors"] == [{"name": "Ada Lovelace"}, {"name": "Alan Turing"}]
    assert paper["authors_total"] == 2
    assert paper["doi"] == "https://doi.org/10.1000/arxiv"
    assert paper["ids"] == {"arxiv": "2301.12345", "doi": "https://doi.org/10.1000/arxiv"}
    assert paper["venue"] == "Journal of Graphs 2024"
    assert paper["comment"] == "12 pages"
    assert paper["subjects"] == ["cs.LG", "cs.AI"]
    assert paper["open_access"] == {"is_oa": True, "oa_status": "green"}
    assert "abstract" not in scholar._parse_arxiv_feed(ARXIV_XML, False)[0][0]

    calls: list[dict[str, Any]] = []

    def fake_text(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return None, ARXIV_XML

    monkeypatch.setattr(scholar, "_request_text", fake_text)
    out = scholar.scholar_action(
        action="search",
        query="graph learning",
        source="arxiv",
        count=2,
        page=2,
        year_from=2020,
        year_to=2024,
        sort="newest",
        include_abstract=True,
        timeout=9,
    )
    assert out["success"] is True and out["source"] == "arxiv"
    assert out["returned"] == 1 and out["total_results"] == 42 and out["has_more"] is True
    assert out["coverage"] == {"queried": ["arxiv"], "failed": [], "skipped": [], "cached": False}
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "GET" and call["url"] == scholar.ARXIV_API_URL and call["timeout"] == 9
    assert call["params"]["search_query"] == 'all:"graph learning" AND submittedDate:[202001010000 TO 202412312359]'
    assert call["params"]["start"] == 2 and call["params"]["max_results"] == 2
    assert call["params"]["sortBy"] == "submittedDate" and call["params"]["sortOrder"] == "descending"
    assert "application/atom+xml" in call["headers"]["Accept"]

    work_calls: list[dict[str, Any]] = []

    def fake_text_work(method, url, **kwargs):
        work_calls.append({"method": method, "url": url, **kwargs})
        return None, ARXIV_XML

    scholar.reset_scholar_state()
    monkeypatch.setattr(scholar, "_request_text", fake_text_work)
    work = scholar.scholar_action(action="work", identifier="arXiv:2301.12345v2", source="auto", timeout=7)
    assert work["success"] is True and work["source"] == "arxiv" and work["action"] == "work"
    assert work["paper"]["arxiv_id"] == "2301.12345"
    assert len(work_calls) == 1
    assert work_calls[0]["url"] == scholar.ARXIV_API_URL
    assert work_calls[0]["params"] == {"id_list": "2301.12345", "max_results": 1}


def test_europepmc_search_normalizes_and_uses_query_params(monkeypatch):
    paper = scholar._normalize_europepmc(_epmc_item(), True)
    assert paper["source"] == "europepmc"
    assert paper["id"] == "https://doi.org/10.1000/epmc"
    assert paper["url"] == "https://doi.org/10.1000/epmc"
    assert paper["doi"] == "https://doi.org/10.1000/epmc"
    assert paper["pmid"] == "12345678" and paper["pmcid"] == "PMC7654321"
    assert paper["title"] == "Cancer & Immunotherapy: A Trial"
    assert paper["abstract"] == "Background Graph & learning works."
    assert paper["year"] == 2024 and paper["published_at"] == "2024-03-02"
    assert paper["authors"] == [
        {"name": "Ada Lovelace", "given": "Ada", "family": "Lovelace"},
        {"name": "Alan Turing", "given": "Alan", "family": "Turing"},
    ]
    assert paper["authors_total"] == 2
    assert paper["venue"] == "Journal of Tests"
    assert paper["type"] == "research-article" and paper["language"] == "eng"
    assert paper["cited_by_count"] == 17 and paper["is_retracted"] is False
    assert paper["ids"] == {
        "europepmc": "MED/12345678",
        "pmid": "12345678",
        "pmcid": "PMC7654321",
        "doi": "https://doi.org/10.1000/epmc",
    }
    assert paper["open_access"] == {
        "is_oa": True,
        "oa_url": "https://europepmc.org/articles/PMC7654321",
    }
    assert paper["fulltext_xml_url"] == "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML"
    assert paper["landing_page_url"] == "https://europepmc.org/articles/PMC7654321"
    assert paper["pdf_url"] == "https://europepmc.org/articles/PMC7654321?pdf=render"
    assert paper["best_oa_location"] == {
        "is_oa": True,
        "pdf_url": "https://europepmc.org/articles/PMC7654321?pdf=render",
        "landing_page_url": "https://europepmc.org/articles/PMC7654321",
    }
    assert paper["primary_location"] == {
        "landing_page_url": "https://europepmc.org/articles/PMC7654321",
        "venue": "Journal of Tests",
    }
    assert paper["subjects"] == ["graph", "learning"]
    assert "abstract" not in scholar._normalize_europepmc(_epmc_item(), False)

    calls: list[dict[str, Any]] = []

    def fake_json(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return None, {"hitCount": 55, "resultList": {"result": [_epmc_item()]}}

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    out = scholar.scholar_action(
        action="search",
        query="cancer immunotherapy",
        source="europepmc",
        count=3,
        page=2,
        year_from=2020,
        year_to=2024,
        open_access_only=True,
        sort="cited",
        timeout=11,
    )
    assert out["success"] is True and out["source"] == "europepmc"
    assert out["returned"] == 1 and out["total_results"] == 55 and out["has_more"] is True
    assert out["coverage"] == {"queried": ["europepmc"], "failed": [], "skipped": [], "cached": False}
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "GET" and call["url"] == scholar.EUROPE_PMC_API_URL + "/search" and call["timeout"] == 11
    assert call["params"] == {
        "query": "(cancer immunotherapy) AND PUB_YEAR:[2020 TO 2024] AND OPEN_ACCESS:y",
        "format": "json",
        "resultType": "core",
        "pageSize": 3,
        "page": 2,
        "sort": "CITED desc",
    }


def test_europepmc_work_routes_pmcid_and_pmid_from_auto(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_json(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        return None, {"resultList": {"result": [_epmc_item()]}}

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    work = scholar.scholar_action(action="work", identifier="PMCID:PMC7654321", source="auto", timeout=8)
    assert work["success"] is True and work["source"] == "europepmc" and work["paper"]["pmcid"] == "PMC7654321"
    assert len(calls) == 1
    assert calls[0]["url"] == scholar.EUROPE_PMC_API_URL + "/search"
    assert calls[0]["params"] == {
        "query": "PMCID:PMC7654321",
        "format": "json",
        "resultType": "core",
        "pageSize": 1,
        "page": 1,
    }
    assert calls[0]["timeout"] == 8

    scholar.reset_scholar_state()
    calls.clear()
    work = scholar.scholar_action(action="work", identifier="PMID:12345678", source="auto")
    assert work["success"] is True and work["source"] == "europepmc"
    assert calls[0]["params"]["query"] == "EXT_ID:12345678 AND SRC:MED"

    scholar.reset_scholar_state()
    calls.clear()
    work = scholar.scholar_action(action="work", identifier="10.1000/epmc", source="europepmc")
    assert work["success"] is True and work["source"] == "europepmc"
    assert calls[0]["params"]["query"] == 'DOI:"10.1000/epmc"'


def test_merge_preserves_openalex_metadata_and_fills_arxiv_fields():
    openalex_paper = scholar._normalize_openalex(_openalex_work(), True)
    arxiv_paper = scholar._parse_arxiv_feed(ARXIV_XML, True)[0][0]
    arxiv_paper["title"] = "Cancer Immunotherapy Trial"
    arxiv_paper["year"] = 2024
    arxiv_paper["doi"] = "https://doi.org/10.1000/shared"
    merged = scholar._merge_scholar_results([("openalex", [openalex_paper]), ("arxiv", [arxiv_paper])])
    assert len(merged) == 1
    paper = merged[0]
    assert paper["source"] == "openalex"
    assert paper["sources"] == ["openalex", "arxiv"]
    assert paper["source_ranks"] == {"openalex": 1, "arxiv": 1}
    assert paper["rrf_score"] == round(1.0 / 61 + 0.85 / 61, 10)
    assert paper["is_retracted"] is False
    assert paper["open_access"] == {"is_oa": True, "oa_status": "gold", "oa_url": "https://oa.example/landing"}
    assert paper["best_oa_location"] == {
        "pdf_url": "https://oa.example/paper.pdf",
        "landing_page_url": "https://oa.example/record",
        "license": "cc-by",
        "version": "publishedVersion",
        "is_oa": True,
        "venue": "OA Mirror",
    }
    assert paper["primary_location"] == {
        "pdf_url": "https://oa.example/paper.pdf",
        "landing_page_url": "https://publisher.example/article",
        "license": "cc-by",
        "version": "publishedVersion",
        "is_oa": True,
        "venue": "Journal of Tests",
    }
    assert paper["cited_by_count"] == 9 and paper["referenced_works_count"] == 3
    assert paper["pdf_url"] == "https://oa.example/paper.pdf"
    assert paper["abstract"] == "We study graph learning. Second line."
    assert paper["arxiv_id"] == "2301.12345"
    assert paper["ids"]["arxiv"] == "2301.12345"
    assert paper["ids"]["openalex"] == "https://openalex.org/W123"
    assert paper["ids"]["doi"] == "https://doi.org/10.1000/shared"
    assert "raw_affiliation_strings" not in json.dumps(paper)


def test_merge_matches_arxiv_id_and_doi_before_title():
    source_rows = [
        (
            "arxiv",
            [
                {
                    "id": "https://arxiv.org/abs/2301.12345",
                    "source": "arxiv",
                    "arxiv_id": "2301.12345",
                    "title": "First arXiv Title",
                    "year": 2024,
                    "url": "https://arxiv.org/abs/2301.12345",
                }
            ],
        ),
        (
            "crossref",
            [
                {
                    "id": "https://doi.org/10.1000/arxivdup",
                    "source": "crossref",
                    "title": "Completely Different Crossref Title",
                    "year": 2020,
                    "url": "https://arxiv.org/abs/2301.12345v2",
                    "doi": "https://doi.org/10.1000/arxivdup",
                }
            ],
        ),
        (
            "europepmc",
            [
                {
                    "id": "https://doi.org/10.1000/arxivdup",
                    "source": "europepmc",
                    "title": "Yet Another EuropePMC Title",
                    "year": 2021,
                    "doi": "https://doi.org/10.1000/ARXIVDUP",
                    "pmid": "12345678",
                }
            ],
        ),
    ]
    merged = scholar._merge_scholar_results(source_rows)
    assert len(merged) == 1
    paper = merged[0]
    assert paper["sources"] == ["arxiv", "crossref", "europepmc"]
    assert paper["source"] == "europepmc"
    assert paper["source_ranks"] == {"arxiv": 1, "crossref": 1, "europepmc": 1}
    assert paper["arxiv_id"] == "2301.12345"
    assert scholar._paper_doi(paper) == "10.1000/arxivdup"
    assert paper["pmid"] == "12345678"
    assert paper["rrf_score"] == round((0.85 + 0.8 + 0.9) / 61, 10)


def test_merge_similar_title_respects_year_guard():
    first = {"source": "europepmc", "title": "Neural Machine Translation with Attention Mechanism", "year": 2021}
    similar = {"source": "arxiv", "title": "Neural Machine Translation with Attention Mechanisms", "year": 2022}
    far_year = {"source": "arxiv", "title": "Neural Machine Translation with Attention Mechanism", "year": 2024}
    merged = scholar._merge_scholar_results([("europepmc", [first]), ("arxiv", [similar, far_year])])
    assert len(merged) == 2
    by_year = {paper["year"]: paper for paper in merged}
    assert by_year[2021]["title"] == "Neural Machine Translation with Attention Mechanism"
    assert by_year[2021]["sources"] == ["europepmc", "arxiv"]
    assert by_year[2021]["source"] == "europepmc"
    assert by_year[2021]["source_ranks"] == {"europepmc": 1, "arxiv": 1}
    assert by_year[2021]["rrf_score"] == round(0.9 / 61 + 0.85 / 61, 10)
    assert by_year[2024]["sources"] == ["arxiv"]
    assert by_year[2024]["source_ranks"] == {"arxiv": 2}
    assert by_year[2024]["rrf_score"] == round(0.85 / 62, 10)


def test_rrf_scores_and_order_are_deterministic():
    source_rows = [
        (
            "openalex",
            [
                {"source": "openalex", "title": "Shared Paper Alpha", "year": 2024, "doi": "https://doi.org/10.1000/a"},
                {"source": "openalex", "title": "Only OpenAlex Beta", "year": 2024, "doi": "https://doi.org/10.1000/b"},
            ],
        ),
        (
            "europepmc",
            [
                {
                    "source": "europepmc",
                    "title": "Only OpenAlex Beta",
                    "year": 2024,
                    "doi": "https://doi.org/10.1000/b",
                },
                {
                    "source": "europepmc",
                    "title": "Only EuropePMC Gamma",
                    "year": 2024,
                    "doi": "https://doi.org/10.1000/c",
                },
            ],
        ),
        (
            "arxiv",
            [
                {"source": "arxiv", "title": "Shared Paper Alpha", "year": 2024, "arxiv_id": "2401.00001"},
                {"source": "arxiv", "title": "Only Arxiv Delta", "year": 2024, "arxiv_id": "2401.00002"},
            ],
        ),
    ]
    snapshot = copy.deepcopy(source_rows)
    merged = scholar._merge_scholar_results(source_rows)
    assert [paper["title"] for paper in merged] == [
        "Only OpenAlex Beta",
        "Shared Paper Alpha",
        "Only EuropePMC Gamma",
        "Only Arxiv Delta",
    ]
    scores = {paper["title"]: paper["rrf_score"] for paper in merged}
    assert scores["Shared Paper Alpha"] == round(1.0 / 61 + 0.85 / 61, 10)
    assert scores["Only OpenAlex Beta"] == round(1.0 / 62 + 0.9 / 61, 10)
    assert scores["Only EuropePMC Gamma"] == round(0.9 / 62, 10)
    assert scores["Only Arxiv Delta"] == round(0.85 / 62, 10)
    assert merged[0]["sources"] == ["openalex", "europepmc"]
    assert merged[0]["source_ranks"] == {"openalex": 2, "europepmc": 1}
    assert scholar._merge_scholar_results(source_rows) == merged
    assert source_rows == snapshot


def test_auto_search_merges_sources_and_reports_coverage(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_json(method, url, **kwargs):
        calls.append({"method": method, "url": url, **kwargs})
        if url == scholar.OPENALEX_API_URL + "/works":
            return None, {"meta": {"count": 1}, "results": [_openalex_work()]}
        if url == scholar.EUROPE_PMC_API_URL + "/search":
            return None, {"hitCount": 1, "resultList": {"result": [_epmc_item()]}}
        if url == scholar.CROSSREF_API_URL + "/works":
            return None, {"message": {"total-results": 1, "items": [_crossref_item()]}}
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    out = scholar.scholar_action(action="search", query="cancer immunotherapy", source="auto", count=5, timeout=7)
    assert out["success"] is True and out["source"] == "auto"
    assert out["coverage"] == {
        "queried": ["europepmc", "openalex", "crossref"],
        "failed": [],
        "skipped": [],
        "cached": False,
    }
    assert out["sources"] == ["europepmc", "openalex", "crossref"]
    assert out["returned"] == 1 and out["total_results"] == 3 and out["has_more"] is False
    assert "source_failures" not in out
    paper = out["results"][0]
    assert paper["source"] == "openalex"
    assert paper["sources"] == ["europepmc", "openalex", "crossref"]
    assert paper["source_ranks"] == {"europepmc": 1, "openalex": 1, "crossref": 1}
    assert paper["rrf_score"] == round((0.9 + 1.0 + 0.8) / 61, 10)
    assert paper["title"] == "Cancer Immunotherapy Trial"
    assert paper["is_retracted"] is False
    assert paper["open_access"] == {"is_oa": True, "oa_status": "gold", "oa_url": "https://oa.example/landing"}
    assert paper["best_oa_location"]["pdf_url"] == "https://oa.example/paper.pdf"
    assert paper["best_oa_location"]["landing_page_url"] == "https://oa.example/record"
    assert paper["primary_location"]["venue"] == "Journal of Tests"
    assert paper["fulltext_xml_url"] == "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML"
    assert paper["pmcid"] == "PMC7654321" and paper["pmid"] == "12345678"
    assert paper["abstract"] == "Background Graph & learning works."
    assert len(calls) == 3
    assert [call["url"] for call in calls] == [
        scholar.EUROPE_PMC_API_URL + "/search",
        scholar.OPENALEX_API_URL + "/works",
        scholar.CROSSREF_API_URL + "/works",
    ]
    assert calls[0]["params"]["query"] == "(cancer immunotherapy)"
    assert calls[1]["params"]["search"] == "cancer immunotherapy"
    assert calls[2]["params"]["query"] == "cancer immunotherapy"
    assert all(call["timeout"] == 7 for call in calls)
    assert "SECRET-SHOULD-NOT-LEAK" not in json.dumps(out)


def test_partial_failure_coverage_cache_hit_and_cooldown_skip(monkeypatch):
    calls: list[str] = []

    def fake_json(method, url, **kwargs):
        calls.append(url)
        if url.startswith(scholar.EUROPE_PMC_API_URL):
            raise _provider_error()
        if url.startswith(scholar.OPENALEX_API_URL):
            return None, {"meta": {"count": 1}, "results": [_openalex_work()]}
        if url.startswith(scholar.CROSSREF_API_URL):
            return None, {"message": {"total-results": 1, "items": [_crossref_item()]}}
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    out = scholar.scholar_action(action="search", query="cancer immunotherapy", source="auto", count=5)
    assert out["success"] is True and out["source"] == "auto"
    assert out["coverage"] == {
        "queried": ["europepmc", "openalex", "crossref"],
        "failed": ["europepmc"],
        "skipped": [],
        "cached": False,
    }
    assert len(out["results"]) == 1 and out["results"][0]["source"] == "openalex"
    assert out["results"][0]["sources"] == ["openalex", "crossref"]
    assert len(out["source_failures"]) == 1
    failure = out["source_failures"][0]
    assert failure["source"] == "europepmc"
    assert failure["error_code"] == "SCHOLAR_PROVIDER_ERROR"
    assert failure["category"] == "rate_limit"
    assert failure["retryable"] is True and failure["upstream_status"] == 429
    assert failure["retry_after_seconds"] == 30.0 and failure["provider_code"] == "ratebad"
    assert "SECRET-SHOULD-NOT-LEAK" not in json.dumps(out)
    assert len(calls) == 3

    cached = scholar.scholar_action(action="search", query="cancer immunotherapy", source="auto", count=5)
    assert cached["success"] is True and cached["coverage"]["cached"] is True
    assert cached["coverage"]["failed"] == ["europepmc"] and cached["coverage"]["skipped"] == []
    assert cached["coverage"]["queried"] == ["europepmc", "openalex", "crossref"]
    assert len(calls) == 3

    scholar.clear_scholar_cache()
    skipped = scholar.scholar_action(action="search", query="cancer immunotherapy", source="auto", count=5)
    assert skipped["success"] is True and skipped["coverage"] == {
        "queried": ["openalex", "crossref"],
        "failed": [],
        "skipped": ["europepmc"],
        "cached": False,
    }
    assert len(calls) == 5
    assert not any(url.startswith(scholar.EUROPE_PMC_API_URL) for url in calls[3:])
    assert skipped["source_failures"][0]["source"] == "europepmc"
    assert len(skipped["results"]) == 1

    scholar.reset_scholar_state()
    calls.clear()
    recovered = scholar.scholar_action(action="search", query="cancer immunotherapy", source="auto", count=5)
    assert recovered["coverage"]["failed"] == ["europepmc"] and recovered["coverage"]["skipped"] == []
    assert len(calls) == 3 and calls[0].startswith(scholar.EUROPE_PMC_API_URL)


def test_all_sources_failure_returns_scholar_error_and_skips_cooled_down(monkeypatch):
    calls: list[str] = []

    def fake_json(method, url, **kwargs):
        calls.append(url)
        raise _provider_error(status=503, retry_after=None, provider_code="SERVER")

    def fake_text(method, url, **kwargs):
        calls.append(url)
        raise _provider_error(status=500, retry_after=None, provider_code="SERVER")

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    monkeypatch.setattr(scholar, "_request_text", fake_text)
    out = scholar.scholar_action(action="search", query="quantum gravity", source="auto", count=5)
    assert out["success"] is False
    assert out["error_code"] == "SCHOLAR_PROVIDER_ERROR"
    assert out["source"] == "arxiv"
    assert "学术接口请求失败" in out["error"]
    assert out["coverage"] == {
        "queried": ["openalex", "crossref", "arxiv"],
        "failed": ["openalex", "crossref", "arxiv"],
        "skipped": [],
        "cached": False,
    }
    assert [failure["source"] for failure in out["source_failures"]] == ["openalex", "crossref", "arxiv"]
    assert [failure["upstream_status"] for failure in out["source_failures"]] == [503, 503, 500]
    assert all(failure["category"] == "server_error" for failure in out["source_failures"])
    assert "SECRET-SHOULD-NOT-LEAK" not in json.dumps(out)
    assert len(calls) == 3

    skipped = scholar.scholar_action(action="search", query="quantum gravity", source="auto", count=5)
    assert skipped["success"] is False and skipped["error_code"] == "SCHOLAR_PROVIDER_ERROR"
    assert skipped["coverage"] == {
        "queried": [],
        "failed": [],
        "skipped": ["openalex", "crossref", "arxiv"],
        "cached": False,
    }
    assert [failure["source"] for failure in skipped["source_failures"]] == ["openalex", "crossref", "arxiv"]
    assert len(calls) == 3


def test_cache_hit_returns_isolated_copy(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_json(method, url, **kwargs):
        calls.append(kwargs)
        return None, {"meta": {"count": 1}, "results": [_openalex_work()]}

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    first = scholar.scholar_action(action="search", query="isolation", source="openalex")
    first["results"][0]["title"] = "MUTATED"
    first["coverage"]["queried"].append("evil")
    second = scholar.scholar_action(action="search", query="isolation", source="openalex")
    assert second["coverage"]["cached"] is True
    assert second["coverage"]["queried"] == ["openalex"]
    assert second["results"][0]["title"] == "Cancer Immunotherapy Trial"
    assert len(calls) == 1


def test_cache_bounded_by_max_entries_and_ttl(monkeypatch):
    monkeypatch.setattr(scholar, "SCHOLAR_CACHE_MAX_ENTRIES", 2)
    calls: list[str] = []

    def fake_json(method, url, **kwargs):
        calls.append(kwargs["params"]["search"])
        return None, {"meta": {"count": 0}, "results": []}

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    for query in ("alpha", "beta", "gamma"):
        out = scholar.scholar_action(action="search", query=query, source="openalex")
        assert out["coverage"]["cached"] is False
    assert calls == ["alpha", "beta", "gamma"]
    assert len(scholar._SCHOLAR_CACHE) == 2

    hit = scholar.scholar_action(action="search", query="gamma", source="openalex")
    assert hit["coverage"]["cached"] is True and calls == ["alpha", "beta", "gamma"]
    evicted = scholar.scholar_action(action="search", query="alpha", source="openalex")
    assert evicted["coverage"]["cached"] is False and calls == ["alpha", "beta", "gamma", "alpha"]

    monkeypatch.setattr(scholar, "SCHOLAR_CACHE_TTL", 0.0)
    for _ in range(2):
        expired = scholar.scholar_action(action="search", query="delta", source="openalex")
        assert expired["coverage"]["cached"] is False
    assert calls[-2:] == ["delta", "delta"] and len(calls) == 6


def test_fulltext_candidates_order_and_jats_cleaning(monkeypatch):
    paper = {
        "source": "europepmc",
        "fulltext_xml_url": "https://oa.example/fulltext.xml",
        "landing_page_url": "https://oa.example/landing",
        "pdf_url": "https://oa.example/paper.pdf",
        "open_access": {"is_oa": True, "oa_url": "https://oa.example/oa.pdf"},
    }
    monkeypatch.setattr(scholar, "MAX_FULLTEXT_CANDIDATES", 10)
    assert scholar._fulltext_candidates(paper) == [
        ("https://oa.example/fulltext.xml", "fulltext_xml"),
        ("https://oa.example/landing", "epmc_landing"),
        ("https://oa.example/paper.pdf", "epmc_pdf"),
        ("https://oa.example/oa.pdf", "epmc_oa_url"),
    ]
    monkeypatch.setattr(scholar, "MAX_FULLTEXT_CANDIDATES", 3)
    assert scholar._fulltext_candidates(paper) == [
        ("https://oa.example/fulltext.xml", "fulltext_xml"),
        ("https://oa.example/landing", "epmc_landing"),
        ("https://oa.example/paper.pdf", "epmc_pdf"),
    ]

    arxiv_paper = scholar._parse_arxiv_feed(ARXIV_XML, True)[0][0]
    assert scholar._fulltext_candidates(arxiv_paper) == [
        ("https://arxiv.org/abs/2301.12345v2", "arxiv_landing"),
        ("http://arxiv.org/pdf/2301.12345v2", "arxiv_pdf"),
    ]
    closed = scholar._normalize_europepmc(
        _epmc_item(isOpenAccess="N", inEPMC="N", inPMC="N", fullTextUrlList={}), False
    )
    assert closed["open_access"] == {"is_oa": False}
    assert "fulltext_xml_url" not in closed and "landing_page_url" not in closed and "best_oa_location" not in closed
    assert scholar._fulltext_candidates(closed) == []

    cleaned = scholar._jats_to_text(JATS_XML)
    assert "Deep Learning for Tests" in cleaned
    assert "Introduction" in cleaned
    assert "Main body text with emphasis and citation 1." in cleaned
    assert "Methods" in cleaned and "Method details." in cleaned
    for dropped in (
        "Secret author note",
        "Acknowledgements",
        "References",
        "Smith J.",
        "Appendix should be dropped",
    ):
        assert dropped not in cleaned
    assert "<" not in cleaned and ">" not in cleaned

    malformed = "<article><body><p>Keep body text.<back><ref-list>Drop reference</ref-list></back></article>"
    assert scholar._jats_to_text(malformed) == "Keep body text."


def test_jats_deep_nesting_does_not_recurse():
    """P2-16：深层嵌套 JATS 不能触发 RecursionError，同时仍清洗 back/ref-list。"""
    depth = 1500
    nested = (
        "<article><body>"
        + "<sec>" * depth
        + "<p>deep body</p>"
        + "</sec>" * depth
        + "</body><back><ref-list>Drop reference</ref-list></back></article>"
    )
    cleaned = scholar._jats_to_text(nested)
    assert "deep body" in cleaned
    assert "Drop reference" not in cleaned


def test_fulltext_europepmc_xml_is_cleaned_and_returned(monkeypatch):
    api_calls: list[dict[str, Any]] = []

    def fake_json(method, url, **kwargs):
        api_calls.append({"method": method, "url": url, **kwargs})
        return None, {"resultList": {"result": [_epmc_item()]}}

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    fetch_calls: list[tuple[Any, ...]] = []

    def fetcher(url, mode, timeout, content_query, max_chars, max_tokens):
        fetch_calls.append((url, mode, timeout, content_query, max_chars, max_tokens))
        return {"success": True, "content": JATS_XML, "format": "xml", "chars": len(JATS_XML)}

    out = scholar.scholar_action(
        action="fulltext",
        identifier="PMC7654321",
        source="auto",
        include_abstract=False,
        fetcher=fetcher,
        fetch_mode="smart",
        timeout=13,
        max_chars=20000,
        content_query="body",
        max_tokens=1000,
    )
    assert out["success"] is True and out["source"] == "europepmc"
    assert out["fulltext_url"] == "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML"
    assert out["fulltext_kind"] == "fulltext_xml"
    assert out["format"] == "text" and out["jats_cleaned"] is True
    assert out["chars"] == len(out["content"])
    assert "Main body text with emphasis and citation 1." in out["content"]
    for dropped in ("Acknowledgements", "References", "Smith J.", "Appendix should be dropped"):
        assert dropped not in out["content"]
    assert out["attempts"] == [
        {
            "url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML",
            "kind": "fulltext_xml",
            "success": True,
        }
    ]
    assert fetch_calls == [
        (
            "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML",
            "smart",
            13,
            "",
            0,
            0,
        )
    ]
    assert len(api_calls) == 1
    assert api_calls[0]["url"] == scholar.EUROPE_PMC_API_URL + "/search"
    assert api_calls[0]["params"]["query"] == "PMCID:PMC7654321"
    assert "abstract" not in out["paper"]
    assert out["paper"]["fulltext_xml_url"] == out["fulltext_url"]


def test_fulltext_jats_is_cleaned_before_max_chars_truncation(monkeypatch):
    """P2-17：必须先完整清洗 JATS 再截断，参考文献不能因截断漏网。"""
    ref_text = "SECRET-REFERENCE-TEXT " * 40
    jats = (
        "<article><body><sec><title>Intro</title><p>"
        + ("Visible body text. " * 30)
        + "</p></sec></body><back><ref-list><ref><element-citation>"
        + ref_text
        + "</element-citation></ref></ref-list></back></article>"
    )

    def fake_json(method, url, **kwargs):
        return None, {"resultList": {"result": [_epmc_item()]}}

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    fetch_calls: list[tuple[Any, ...]] = []

    def fetcher(url, mode, timeout, content_query, max_chars, max_tokens):
        fetch_calls.append((url, mode, timeout, content_query, max_chars, max_tokens))
        # 模拟真实 smart3w_fetch：给定 max_chars 时会在清洗前切碎 XML。
        content = jats[:max_chars] if max_chars > 0 else jats
        return {"success": True, "content": content, "format": "xml", "chars": len(content)}

    out = scholar.scholar_action(
        action="fulltext",
        identifier="PMC7654321",
        source="auto",
        fetcher=fetcher,
        max_chars=300,
        max_tokens=0,
        content_query="",
        include_abstract=False,
    )
    assert out["success"] is True and out["jats_cleaned"] is True
    assert out["format"] == "text"
    assert len(out["content"]) <= 300 and out["truncated"] is True
    assert out["chars"] == len(out["content"])
    assert "Visible body text." in out["content"]
    assert "SECRET-REFERENCE-TEXT" not in out["content"]
    assert "SECRET-REFERENCE-TEXT" not in json.dumps(out)
    assert fetch_calls[0][3:] == ("", 0, 0)


def test_fulltext_europepmc_falls_back_to_landing_after_xml_failure(monkeypatch):
    def fake_json(method, url, **kwargs):
        return None, {"resultList": {"result": [_epmc_item()]}}

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    fetched: list[str] = []

    def fetcher(url, *args):
        fetched.append(url)
        if url.endswith("/fullTextXML"):
            return {"success": False, "error": "timeout", "error_code": "FETCH_TIMEOUT"}
        return {"success": True, "content": "Landing body", "format": "markdown", "chars": 12}

    out = scholar.scholar_action(
        action="fulltext", identifier="PMC7654321", source="auto", fetcher=fetcher, fetch_mode="get"
    )
    assert out["success"] is True and out["source"] == "europepmc"
    assert fetched == [
        "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML",
        "https://europepmc.org/articles/PMC7654321",
    ]
    assert out["fulltext_url"] == "https://europepmc.org/articles/PMC7654321"
    assert out["fulltext_kind"] == "epmc_landing"
    assert out["content"] == "Landing body" and out["format"] == "markdown"
    assert "jats_cleaned" not in out
    assert out["attempts"] == [
        {
            "url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC7654321/fullTextXML",
            "kind": "fulltext_xml",
            "success": False,
            "error_code": "FETCH_TIMEOUT",
            "error": "timeout",
        },
        {
            "url": "https://europepmc.org/articles/PMC7654321",
            "kind": "epmc_landing",
            "success": True,
        },
    ]


def test_fulltext_europepmc_closed_returns_no_open_access(monkeypatch):
    def fake_json(method, url, **kwargs):
        return None, {
            "resultList": {"result": [_epmc_item(isOpenAccess="N", inEPMC="N", inPMC="N", fullTextUrlList={})]}
        }

    monkeypatch.setattr(scholar, "_request_json", fake_json)
    called: list[str] = []

    def fetcher(url, *args):
        called.append(url)
        return {"success": True, "content": "should not fetch"}

    out = scholar.scholar_action(action="fulltext", identifier="PMC7654321", source="auto", fetcher=fetcher)
    assert out["success"] is False and out["error_code"] == "NO_OPEN_ACCESS"
    assert out["source"] == "europepmc" and out["attempts"] == []
    assert called == []
    assert out["paper"]["open_access"] == {"is_oa": False}


def test_fulltext_arxiv_uses_arxiv_work_and_falls_back_to_pdf(monkeypatch):
    text_calls: list[dict[str, Any]] = []

    def fake_text(method, url, **kwargs):
        text_calls.append({"method": method, "url": url, **kwargs})
        return None, ARXIV_XML

    monkeypatch.setattr(scholar, "_request_text", fake_text)
    fetched: list[str] = []

    def fetcher(url, *args):
        fetched.append(url)
        if url == "https://arxiv.org/abs/2301.12345v2":
            return {"success": False, "error": "landing blocked", "error_code": "FETCH_FAILED"}
        return {"success": True, "content": "arxiv pdf body", "format": "text"}

    out = scholar.scholar_action(action="fulltext", identifier="arXiv:2301.12345v2", source="auto", fetcher=fetcher)
    assert out["success"] is True and out["source"] == "arxiv"
    assert out["identifier"] == "arXiv:2301.12345v2"
    assert len(text_calls) == 1
    assert text_calls[0]["url"] == scholar.ARXIV_API_URL
    assert text_calls[0]["params"] == {"id_list": "2301.12345", "max_results": 1}
    assert fetched == [
        "https://arxiv.org/abs/2301.12345v2",
        "http://arxiv.org/pdf/2301.12345v2",
    ]
    assert out["fulltext_kind"] == "arxiv_pdf"
    assert out["fulltext_url"] == "http://arxiv.org/pdf/2301.12345v2"
    assert out["content"] == "arxiv pdf body"
    assert [attempt["kind"] for attempt in out["attempts"]] == ["arxiv_landing", "arxiv_pdf"]
    assert out["attempts"][0]["success"] is False and out["attempts"][1]["success"] is True
