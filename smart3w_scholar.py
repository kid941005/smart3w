"""学术检索与开放获取全文：OpenAlex + Crossref + arXiv + Europe PMC。

只读公开元数据 API；不改动 Smart3W 通用网页搜索 provider 链。所有返回字段为
白名单干净 JSON，绝不回显 API key 或上游原始错误体。
"""

from __future__ import annotations

import copy
import difflib
import html
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any, Callable, TypeGuard
from xml.etree import ElementTree as ET

from smart3w_content import filter_content
from smart3w_fetch_utils import apply_window
from smart3w_provider_health import classify_provider_error, cooldown_seconds_for, parse_retry_after
from smart3w_search_providers import ProviderError, _request_json, _request_text
from smart3w_version import __version__

OPENALEX_API_URL = "https://api.openalex.org"
CROSSREF_API_URL = "https://api.crossref.org"
ARXIV_API_URL = "https://export.arxiv.org/api/query"
EUROPE_PMC_API_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest"
OPENALEX_KEY_ENVS = ("SMART3W_OPENALEX_API_KEY", "OPENALEX_API_KEY")
SCHOLAR_ACTIONS = ("search", "work", "citations", "references", "fulltext")
SCHOLAR_SOURCES = ("auto", "openalex", "crossref", "arxiv", "europepmc")
SCHOLAR_SORTS = ("relevance", "cited", "newest")
SCHOLAR_FETCH_MODES = ("smart", "get", "fetch", "stealthy")
MAX_SCHOLAR_COUNT = 25
MAX_SCHOLAR_PAGE = 50
MAX_ABSTRACT_CHARS = 4000
MAX_AUTHORS = 100
MAX_FULLTEXT_CANDIDATES = 3
RRF_K = 60
SOURCE_WEIGHTS: dict[str, float] = {
    "openalex": 1.0,
    "europepmc": 0.9,
    "arxiv": 0.85,
    "crossref": 0.8,
}
SCHOLAR_CACHE_TTL = 300.0
SCHOLAR_CACHE_MAX_ENTRIES = 256
SIMILAR_TITLE_THRESHOLD = 0.92
SIMILAR_TITLE_MIN_LENGTH = 16
_SOURCE_METADATA_PRIORITY = {"openalex": 4, "europepmc": 3, "arxiv": 2, "crossref": 1}
_OA_WORK_FIELDS = (
    "id",
    "doi",
    "title",
    "display_name",
    "publication_year",
    "publication_date",
    "type",
    "language",
    "is_retracted",
    "authorships",
    "primary_location",
    "best_oa_location",
    "open_access",
    "cited_by_count",
    "referenced_works_count",
    "ids",
)
_OA_RELATION_FIELDS = ("id", "doi", "title", "display_name", "publication_year", "referenced_works")

ScholarFetcher = Callable[[str, str, int, str, int, int], dict[str, Any]]


class ScholarError(RuntimeError):
    """学术来源/参数错误；字段已被白名单化，可直接映射到工具返回。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SCHOLAR_PROVIDER_ERROR",
        category: str = "",
        retryable: bool = False,
        status: int = 0,
        retry_after_seconds: float | None = None,
        provider_code: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.category = category
        self.retryable = retryable
        self.status = status
        self.retry_after_seconds = retry_after_seconds
        self.provider_code = provider_code


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _nonneg_int(value: object) -> int | None:
    if _is_int(value) and value >= 0:
        return value
    return None


def _clean_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = html.unescape(value)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _http_url(value: object) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return ""
        if parts.username is not None or getattr(parts, "pass" + "word") is not None:
            return ""
    except ValueError:
        return ""
    return text


def _argument_error(message: str, action: object) -> dict[str, Any]:
    return {
        "success": False,
        "action": action if isinstance(action, str) else "",
        "error": message,
        "error_code": "INVALID_ARGUMENT",
    }


def _bare_doi(identifier: str) -> str:
    raw = identifier.strip()
    lowered = raw.lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/"):
        if lowered.startswith(prefix):
            raw = raw[len(prefix) :]
            break
    else:
        if lowered.startswith("doi:"):
            raw = raw[4:]
    raw = raw.strip()
    if raw.startswith("10.") and "/" in raw and not any(ch.isspace() for ch in raw):
        return raw
    return ""


def _short_openalex(value: object) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    lowered = raw.lower()
    for prefix in ("https://openalex.org/", "http://openalex.org/"):
        if lowered.startswith(prefix):
            raw = raw[len(prefix) :]
            break
    if re.fullmatch(r"[Ww][0-9]+", raw):
        return raw.upper()
    return ""


def _identifier_kind(identifier: str) -> str:
    if _short_openalex(identifier):
        return "openalex"
    if _bare_doi(identifier):
        return "doi"
    if _bare_arxiv(identifier):
        return "arxiv"
    if _europepmc_identifier(identifier)[0]:
        return "europepmc"
    return ""


def _bare_arxiv(identifier: str) -> str:
    if not isinstance(identifier, str):
        return ""
    raw = identifier.strip()
    if not raw:
        return ""
    lowered = raw.lower()
    for prefix in (
        "https://arxiv.org/abs/",
        "http://arxiv.org/abs/",
        "https://arxiv.org/pdf/",
        "http://arxiv.org/pdf/",
        "https://export.arxiv.org/abs/",
        "http://export.arxiv.org/abs/",
        "https://www.arxiv.org/abs/",
        "arxiv:",
    ):
        if lowered.startswith(prefix):
            raw = raw[len(prefix) :]
            break
    raw = raw.strip().rstrip("/")
    if raw.lower().endswith(".pdf"):
        raw = raw[:-4]
    match = re.fullmatch(r"(?i)(\d{4}\.\d{4,5})(?:v\d+)?", raw)
    if match:
        return match.group(1)
    match = re.fullmatch(r"(?i)([a-z][a-z-]*(?:\.[a-z]{2})?)/(\d{7})(?:v\d+)?", raw)
    if match:
        return f"{match.group(1).lower()}/{match.group(2)}"
    return ""


def _europepmc_identifier(identifier: str) -> tuple[str, str]:
    if not isinstance(identifier, str):
        return ("", "")
    raw = identifier.strip()
    if not raw:
        return ("", "")
    match = re.fullmatch(r"(?i)(PMC\d+)", raw)
    if match:
        return ("pmcid", match.group(1).upper())
    match = re.fullmatch(r"(?i)(?:pmcid|pmc)\s*[:=]\s*(PMC\d+)", raw)
    if match:
        return ("pmcid", match.group(1).upper())
    match = re.fullmatch(r"(?i)(?:pmid|ext_id|europepmc)\s*[:=]\s*(\d{1,9})", raw)
    if match:
        return ("pmid", match.group(1))
    match = re.fullmatch(r"(?i)MED/(\d{1,9})", raw)
    if match:
        return ("pmid", match.group(1))
    if re.fullmatch(r"\d{1,9}", raw):
        return ("pmid", raw)
    return ("", "")


_BIOMEDICAL_TERMS = (
    "cancer",
    "tumor",
    "tumour",
    "oncology",
    "carcinoma",
    "clinical",
    "clinic",
    "patient",
    "patients",
    "disease",
    "diseases",
    "medicine",
    "medical",
    "biomedical",
    "gene",
    "genes",
    "genetic",
    "genomics",
    "genome",
    "protein",
    "proteins",
    "cell",
    "cells",
    "cellular",
    "covid",
    "sars-cov-2",
    "sars",
    "vaccine",
    "vaccines",
    "drug",
    "drugs",
    "therapy",
    "therapies",
    "treatment",
    "epidemiology",
    "epidemic",
    "pandemic",
    "health",
    "healthcare",
    "mutation",
    "mutations",
    "rna",
    "dna",
    "enzyme",
    "enzymes",
    "receptor",
    "receptors",
    "immune",
    "immunity",
    "immunology",
    "microbiome",
    "neuron",
    "neurons",
    "neuroscience",
    "cardio",
    "cardiac",
    "diabetes",
    "virus",
    "viral",
    "bacteria",
    "bacterial",
    "antibiotic",
    "antibiotics",
    "biomarker",
    "biomarkers",
    "pathology",
    "physiology",
    "pharmacology",
    "pubmed",
    "pmc",
    "europe pmc",
    "europepmc",
    "randomized",
    "cohort",
    "meta-analysis",
    "case report",
    "hospital",
    "surgery",
    "diagnosis",
    "prognosis",
    "mortality",
    "inflammation",
    "metabolism",
    "biochemistry",
    "molecular",
    "tissue",
    "brain",
    "alzheimer",
    "parkinson",
    "autism",
    "obesity",
    "hypertension",
    "stroke",
    "infection",
    "infectious",
    "immunotherapy",
    "chemotherapy",
    "radiology",
    "hiv",
    "malaria",
    "tuberculosis",
)
_ARXIV_TERMS = (
    "arxiv",
    "preprint",
    "quantum",
    "physics",
    "astrophysics",
    "cosmology",
    "mathematics",
    "theorem",
    "topology",
    "algebra",
    "machine learning",
    "deep learning",
    "neural network",
    "neural networks",
    "computer vision",
    "natural language processing",
    "algorithm",
    "algorithms",
    "distributed systems",
    "operating system",
    "compiler",
    "programming language",
    "cryptography",
    "graph neural",
    "reinforcement learning",
    "statistical mechanics",
    "condensed matter",
    "high energy physics",
    "string theory",
    "differential equation",
    "number theory",
    "robotics",
    "llm",
    "transformer",
    "diffusion model",
)
_CJK_BIOMEDICAL_TERMS = (
    "癌",
    "肿瘤",
    "医学",
    "医疗",
    "临床",
    "患者",
    "疾病",
    "基因",
    "蛋白",
    "细胞",
    "疫苗",
    "药物",
    "治疗",
    "免疫",
    "流行病",
    "健康",
    "病毒",
    "细菌",
    "感染",
    "生物",
    "组学",
    "药理",
    "病理",
    "生理",
    "诊断",
    "预后",
    "手术",
    "医院",
    "糖尿病",
    "高血压",
    "心血管",
    "神经",
    "抑郁",
    "炎症",
    "代谢",
    "分子",
    "组织",
    "器官",
)
_CJK_ARXIV_TERMS = (
    "量子",
    "物理",
    "数学",
    "定理",
    "拓扑",
    "代数",
    "机器学习",
    "深度学习",
    "神经网络",
    "计算机视觉",
    "自然语言",
    "算法",
    "密码",
    "编译",
    "操作系统",
    "分布式",
    "天体",
    "宇宙",
    "粒子",
    "凝聚态",
    "机器人",
    "大模型",
    "人工智能",
    "强化学习",
    "图神经网络",
)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")
_BIOMEDICAL_RE = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(re.escape(t) for t in sorted(_BIOMEDICAL_TERMS, key=len, reverse=True))
    + r")(?![a-z0-9])"
)
_ARXIV_RE = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(re.escape(t) for t in sorted(_ARXIV_TERMS, key=len, reverse=True)) + r")(?![a-z0-9])"
)


def _is_biomedical_topic(query: str) -> bool:
    lowered = query.lower()
    if _BIOMEDICAL_RE.search(lowered):
        return True
    return any(term in query for term in _CJK_BIOMEDICAL_TERMS)


def _is_arxiv_topic(query: str) -> bool:
    lowered = query.lower()
    if _ARXIV_RE.search(lowered):
        return True
    return any(term in query for term in _CJK_ARXIV_TERMS)


def _route_search_sources(query: str, open_access_only: bool, source: str) -> list[str]:
    if source != "auto":
        return [source]
    biomedical = _is_biomedical_topic(query)
    if open_access_only:
        if biomedical:
            return ["europepmc", "openalex"]
        return ["openalex"]
    if biomedical:
        return ["europepmc", "openalex", "crossref"]
    if _is_arxiv_topic(query) or _CJK_RE.search(query):
        return ["openalex", "crossref", "arxiv"]
    return ["openalex", "crossref"]


def _openalex_key() -> str:
    for name in OPENALEX_KEY_ENVS:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _oa_error(source: str, exc: ProviderError) -> ScholarError:
    category = classify_provider_error(exc)
    retry_after = parse_retry_after(exc.retry_after) if exc.retry_after is not None else None
    detail = category or "unknown"
    if exc.status:
        detail += f", HTTP {exc.status}"
    if retry_after is not None:
        detail += f", 约 {max(1, int(retry_after + 0.999))} 秒后重试"
    return ScholarError(
        f"{source} 学术接口请求失败（{detail}）",
        category=category,
        retryable=bool(exc.retryable),
        status=exc.status,
        retry_after_seconds=retry_after,
        provider_code=_safe_provider_code(exc.provider_code),
    )


def _safe_provider_code(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"[^a-zA-Z0-9_.:-]", "", value)[:64].lower()


def _invalid_response(source: str) -> ScholarError:
    return ScholarError(
        f"{source} 学术接口返回了无法识别的响应",
        category="invalid_response",
        retryable=True,
    )


def _get_json(source: str, base: str, path: str, params: dict[str, Any], timeout: int) -> dict[str, Any]:
    try:
        _, payload = _request_json(
            "GET",
            base + path,
            headers={"Accept": "application/json", "User-Agent": f"Smart3W/{__version__}"},
            params=params or None,
            timeout=timeout,
        )
    except ProviderError as exc:
        raise _oa_error(source, exc) from None
    return payload


def _oa_params(fields: tuple[str, ...], include_abstract: bool) -> dict[str, Any]:
    selected = list(fields)
    if include_abstract:
        selected.append("abstract_inverted_index")
    params: dict[str, Any] = {"select": ",".join(selected)}
    key = _openalex_key()
    if key:
        params["api_key"] = key
    return params


def _openalex_abstract(index: object) -> str:
    if not isinstance(index, dict):
        return ""
    placed: dict[int, str] = {}
    for word, positions in index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for position in positions:
            if _is_int(position) and 0 <= position < 10000:
                placed.setdefault(position, word)
    if not placed:
        return ""
    highest = max(placed)
    tokens = [placed.get(i, "") for i in range(highest + 1)]
    return _clean_text(" ".join(tokens), MAX_ABSTRACT_CHARS)


def _oa_authors(value: object) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(value, list):
        return [], 0
    authors: list[dict[str, Any]] = []
    for item in value[:MAX_AUTHORS]:
        if not isinstance(item, dict):
            continue
        author = item.get("author")
        if not isinstance(author, dict):
            continue
        name = _clean_text(author.get("display_name"), 300)
        if not name:
            continue
        row: dict[str, Any] = {"name": name}
        orcid = _http_url(author.get("orcid"))
        if orcid:
            row["orcid"] = orcid
        institutions: list[str] = []
        raw_institutions = item.get("institutions")
        if isinstance(raw_institutions, list):
            for inst in raw_institutions[:20]:
                if isinstance(inst, dict):
                    label = _clean_text(inst.get("display_name"), 300)
                    if label and label not in institutions:
                        institutions.append(label)
        if institutions:
            row["institutions"] = institutions
        authors.append(row)
    return authors, len(value)


def _oa_location(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    row: dict[str, Any] = {}
    pdf_url = _http_url(value.get("pdf_url"))
    landing = _http_url(value.get("landing_page_url"))
    if pdf_url:
        row["pdf_url"] = pdf_url
    if landing:
        row["landing_page_url"] = landing
    license_value = _clean_text(value.get("license"), 100)
    if license_value:
        row["license"] = license_value
    version = _clean_text(value.get("version"), 100)
    if version:
        row["version"] = version
    if isinstance(value.get("is_oa"), bool):
        row["is_oa"] = value["is_oa"]
    source = value.get("source")
    if isinstance(source, dict):
        venue = _clean_text(source.get("display_name"), 500)
        if venue:
            row["venue"] = venue
    return row or None


def _normalize_openalex(work: dict[str, Any], include_abstract: bool) -> dict[str, Any]:
    doi_url = _http_url(work.get("doi"))
    ids: dict[str, str] = {}
    raw_ids = work.get("ids")
    if isinstance(raw_ids, dict):
        for key in ("openalex", "doi", "pmid", "pmcid"):
            url = _http_url(raw_ids.get(key))
            if url:
                ids[key] = url
    work_id = _http_url(work.get("id"))
    authors, authors_total = _oa_authors(work.get("authorships"))
    primary_raw = work.get("primary_location")
    primary = _oa_location(primary_raw)
    best = _oa_location(work.get("best_oa_location"))
    venue = ""
    if isinstance(primary_raw, dict) and isinstance(primary_raw.get("source"), dict):
        source = primary_raw["source"]
        venue = _clean_text(source.get("display_name"), 500)
    open_access_raw = work.get("open_access")
    open_access: dict[str, Any] = {"is_oa": False}
    if isinstance(open_access_raw, dict):
        if isinstance(open_access_raw.get("is_oa"), bool):
            open_access["is_oa"] = open_access_raw["is_oa"]
        status = _clean_text(open_access_raw.get("oa_status"), 50)
        if status:
            open_access["oa_status"] = status
        oa_url = _http_url(open_access_raw.get("oa_url"))
        if oa_url:
            open_access["oa_url"] = oa_url
    paper: dict[str, Any] = {
        "id": work_id,
        "source": "openalex",
        "title": _clean_text(work.get("display_name") or work.get("title"), 1000),
        "url": doi_url or work_id,
    }
    if doi_url:
        paper["doi"] = doi_url
    if ids:
        paper["ids"] = ids
    year = _nonneg_int(work.get("publication_year"))
    if year is not None:
        paper["year"] = year
    published = _clean_text(work.get("publication_date"), 30)
    if published:
        paper["published_at"] = published
    for key in ("type", "language"):
        value = _clean_text(work.get(key), 100)
        if value:
            paper[key] = value
    if isinstance(work.get("is_retracted"), bool):
        paper["is_retracted"] = work["is_retracted"]
    paper["authors"] = authors
    paper["authors_total"] = authors_total
    if venue:
        paper["venue"] = venue
    if isinstance(primary_raw, dict) and isinstance(primary_raw.get("source"), dict):
        publisher = _clean_text(primary_raw["source"].get("host_organization_name"), 500)
        if publisher:
            paper["publisher"] = publisher
    for key in ("cited_by_count", "referenced_works_count"):
        count = _nonneg_int(work.get(key))
        if count is not None:
            paper[key] = count
    paper["open_access"] = open_access
    if primary:
        paper["primary_location"] = primary
    if best:
        paper["best_oa_location"] = best
    pdf_url = (best or {}).get("pdf_url") or (primary or {}).get("pdf_url")
    if pdf_url:
        paper["pdf_url"] = pdf_url
    landing = (primary or {}).get("landing_page_url") or doi_url
    if landing:
        paper["landing_page_url"] = landing
    if include_abstract:
        abstract = _openalex_abstract(work.get("abstract_inverted_index"))
        if abstract:
            paper["abstract"] = abstract
    return paper


def _crossref_date(item: dict[str, Any]) -> str:
    for key in ("published-online", "published-print", "issued", "published", "created"):
        block = item.get(key)
        if not isinstance(block, dict):
            continue
        date_parts = block.get("date-parts")
        if not isinstance(date_parts, list) or not date_parts:
            continue
        parts = date_parts[0]
        if not isinstance(parts, list) or not parts:
            continue
        values = [int(p) if _is_int(p) else -1 for p in parts[:3]]
        if not 0 < values[0] <= 9999:
            continue
        if len(values) >= 2 and 1 <= values[1] <= 12:
            if len(values) >= 3 and 1 <= values[2] <= 31:
                return f"{values[0]:04d}-{values[1]:02d}-{values[2]:02d}"
            return f"{values[0]:04d}-{values[1]:02d}"
        return f"{values[0]:04d}"
    return ""


def _crossref_authors(value: object) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(value, list):
        return [], 0
    authors: list[dict[str, Any]] = []
    for item in value[:MAX_AUTHORS]:
        if not isinstance(item, dict):
            continue
        family = _clean_text(item.get("family"), 200)
        given = _clean_text(item.get("given"), 200)
        name = _clean_text(item.get("name"), 300) or " ".join(part for part in (given, family) if part)
        if not name:
            continue
        row: dict[str, Any] = {"name": name}
        if given:
            row["given"] = given
        if family:
            row["family"] = family
        orcid = _http_url(item.get("ORCID"))
        if orcid:
            row["orcid"] = orcid
        affiliations: list[str] = []
        raw_affiliations = item.get("affiliation")
        if isinstance(raw_affiliations, list):
            for aff in raw_affiliations[:20]:
                if isinstance(aff, dict):
                    label = _clean_text(aff.get("name"), 300)
                    if label and label not in affiliations:
                        affiliations.append(label)
        if affiliations:
            row["affiliations"] = affiliations
        authors.append(row)
    return authors, len(value)


def _normalize_crossref(item: dict[str, Any], include_abstract: bool) -> dict[str, Any]:
    doi_bare = _clean_text(item.get("DOI"), 300)
    doi_url = f"https://doi.org/{doi_bare}" if doi_bare else ""
    titles = item.get("title")
    title = ""
    if isinstance(titles, list):
        for value in titles:
            title = _clean_text(value, 1000)
            if title:
                break
    authors, authors_total = _crossref_authors(item.get("author"))
    paper: dict[str, Any] = {
        "id": doi_url or _http_url(item.get("URL")),
        "source": "crossref",
        "title": title,
        "url": _http_url(item.get("URL")) or doi_url,
        "authors": authors,
        "authors_total": authors_total,
    }
    if doi_url:
        paper["doi"] = doi_url
    published = _crossref_date(item)
    if published:
        paper["published_at"] = published
    for key in ("type", "publisher", "language"):
        value = _clean_text(item.get(key), 500)
        if value:
            paper[key] = value
    for key, target in (("container-title", "venue"),):
        raw = item.get(key)
        if isinstance(raw, list):
            for entry in raw:
                value = _clean_text(entry, 500)
                if value:
                    paper[target] = value
                    break
    for key, target in (("is-referenced-by-count", "cited_by_count"), ("references-count", "referenced_works_count")):
        count = _nonneg_int(item.get(key))
        if count is not None:
            paper[target] = count
    subjects: list[str] = []
    raw_subjects = item.get("subject")
    if isinstance(raw_subjects, list):
        for subject in raw_subjects[:20]:
            value = _clean_text(subject, 200)
            if value and value not in subjects:
                subjects.append(value)
    if subjects:
        paper["subjects"] = subjects
    pdf_url = ""
    links = item.get("link")
    if isinstance(links, list):
        for link in links:
            if not isinstance(link, dict):
                continue
            content_type = str(link.get("content-type") or "").lower()
            url = _http_url(link.get("URL"))
            if url and content_type.startswith("application/pdf"):
                pdf_url = url
                break
    if pdf_url:
        paper["pdf_url"] = pdf_url
    landing = ""
    resource = item.get("resource")
    if isinstance(resource, dict) and isinstance(resource.get("primary"), dict):
        landing = _http_url(resource["primary"].get("URL"))
    if landing:
        paper["landing_page_url"] = landing
    if include_abstract:
        abstract = _clean_text(item.get("abstract"), MAX_ABSTRACT_CHARS)
        if abstract:
            paper["abstract"] = abstract
    return paper


def _openalex_filters(year_from: int, year_to: int, open_access_only: bool) -> str:
    parts: list[str] = []
    if year_from:
        parts.append(f"from_publication_date:{year_from:04d}-01-01")
    if year_to:
        parts.append(f"to_publication_date:{year_to:04d}-12-31")
    if open_access_only:
        parts.append("is_oa:true")
    return ",".join(parts)


def _oa_search(
    query: str,
    count: int,
    page: int,
    year_from: int,
    year_to: int,
    open_access_only: bool,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> tuple[list[dict[str, Any]], int | None]:
    params = _oa_params(_OA_WORK_FIELDS, include_abstract)
    params.update({"search": query, "page": page, "per-page": count})
    filters = _openalex_filters(year_from, year_to, open_access_only)
    if filters:
        params["filter"] = filters
    sort_value = {"cited": "cited_by_count:desc", "newest": "publication_date:desc"}.get(sort)
    if sort_value:
        params["sort"] = sort_value
    payload = _get_json("openalex", OPENALEX_API_URL, "/works", params, timeout)
    rows = payload.get("results")
    if not isinstance(rows, list):
        raise _invalid_response("openalex")
    results = [_normalize_openalex(row, include_abstract) for row in rows if isinstance(row, dict)]
    meta = payload.get("meta")
    total = _nonneg_int(meta.get("count")) if isinstance(meta, dict) else None
    return results, total


def _crossref_search(
    query: str,
    count: int,
    page: int,
    year_from: int,
    year_to: int,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> tuple[list[dict[str, Any]], int | None]:
    # Crossref works 列表用 offset 分页；旧的 page 参数现在会返回 400 unknown-parameter。
    params: dict[str, Any] = {"query": query, "rows": count, "offset": (page - 1) * count}
    filters: list[str] = []
    if year_from:
        filters.append(f"from-pub-date:{year_from:04d}-01-01")
    if year_to:
        filters.append(f"until-pub-date:{year_to:04d}-12-31")
    if filters:
        params["filter"] = ",".join(filters)
    sort_value = {"cited": "is-referenced-by-count", "newest": "published"}.get(sort)
    if sort_value:
        params["sort"] = sort_value
        params["order"] = "desc"
    payload = _get_json("crossref", CROSSREF_API_URL, "/works", params, timeout)
    message = payload.get("message")
    if not isinstance(message, dict):
        raise _invalid_response("crossref")
    items = message.get("items")
    if not isinstance(items, list):
        raise _invalid_response("crossref")
    results = [_normalize_crossref(item, include_abstract) for item in items if isinstance(item, dict)]
    return results, _nonneg_int(message.get("total-results"))


def _oa_resolve(identifier: str, timeout: int) -> dict[str, Any]:
    short = _short_openalex(identifier)
    bare = _bare_doi(identifier)
    segment = short or ("doi:" + bare)
    params = _oa_params(_OA_RELATION_FIELDS, False)
    payload = _get_json(
        "openalex", OPENALEX_API_URL, "/works/" + urllib.parse.quote(segment, safe=":"), params, timeout
    )
    if not isinstance(payload.get("id"), str):
        raise _invalid_response("openalex")
    return payload


def _oa_work(identifier: str, include_abstract: bool, timeout: int) -> dict[str, Any]:
    short = _short_openalex(identifier)
    bare = _bare_doi(identifier)
    segment = short or ("doi:" + bare)
    params = _oa_params(_OA_WORK_FIELDS, include_abstract)
    raw = _get_json("openalex", OPENALEX_API_URL, "/works/" + urllib.parse.quote(segment, safe=":"), params, timeout)
    if not isinstance(raw.get("id"), str):
        raise _invalid_response("openalex")
    return _normalize_openalex(raw, include_abstract)


def _crossref_work(dois: str, include_abstract: bool, timeout: int) -> dict[str, Any]:
    payload = _get_json("crossref", CROSSREF_API_URL, "/works/" + urllib.parse.quote(dois, safe=""), {}, timeout)
    message = payload.get("message")
    if not isinstance(message, dict):
        raise _invalid_response("crossref")
    return _normalize_crossref(message, include_abstract)


_ATOM_NS = "http://www.w3.org/2005/Atom"
_ARXIV_NS = "http://arxiv.org/schemas/atom"
_OPENSEARCH_NS = "http://a9.com/-/spec/opensearch/1.1/"


def _get_text(source: str, url: str, params: dict[str, Any], timeout: int) -> str:
    try:
        _, text = _request_text(
            "GET",
            url,
            headers={
                "Accept": "application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.1",
                "User-Agent": f"Smart3W/{__version__}",
            },
            params=params or None,
            timeout=timeout,
        )
    except ProviderError as exc:
        raise _oa_error(source, exc) from None
    if not isinstance(text, str):
        raise _invalid_response(source)
    return text


def _arxiv_abs_url(entry_id: str, bare: str) -> str:
    url = _http_url(entry_id)
    if url:
        parsed = urllib.parse.urlsplit(url)
        if parsed.netloc.lower().endswith("arxiv.org"):
            return urllib.parse.urlunsplit(("https", parsed.netloc, parsed.path, "", ""))
        return url
    return f"https://arxiv.org/abs/{bare}" if bare else ""


def _normalize_arxiv_entry(entry: ET.Element, include_abstract: bool) -> dict[str, Any]:
    entry_id = _clean_text(entry.findtext(f"{{{_ATOM_NS}}}id"), 500)
    bare = _bare_arxiv(entry_id)
    url = _arxiv_abs_url(entry_id, bare)
    title = _clean_text(entry.findtext(f"{{{_ATOM_NS}}}title"), 1000)
    published = _clean_text(entry.findtext(f"{{{_ATOM_NS}}}published"), 40)
    published_at = ""
    year: int | None = None
    date_match = re.match(r"(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?", published)
    if date_match:
        year = int(date_match.group(1))
        if date_match.group(2) and date_match.group(3):
            published_at = f"{date_match.group(1)}-{date_match.group(2)}-{date_match.group(3)}"
        elif date_match.group(2):
            published_at = f"{date_match.group(1)}-{date_match.group(2)}"
        else:
            published_at = date_match.group(1)
    author_elements = entry.findall(f"{{{_ATOM_NS}}}author")
    authors: list[dict[str, Any]] = []
    for author_el in author_elements[:MAX_AUTHORS]:
        name = _clean_text(author_el.findtext(f"{{{_ATOM_NS}}}name"), 300)
        if name:
            authors.append({"name": name})
    paper: dict[str, Any] = {
        "id": url or (f"https://arxiv.org/abs/{bare}" if bare else ""),
        "source": "arxiv",
        "title": title,
        "url": url or (f"https://arxiv.org/abs/{bare}" if bare else ""),
        "authors": authors,
        "authors_total": len(author_elements),
        "open_access": {"is_oa": True, "oa_status": "green"},
    }
    if bare:
        paper["arxiv_id"] = bare
        paper["ids"] = {"arxiv": bare}
    if year is not None:
        paper["year"] = year
    if published_at:
        paper["published_at"] = published_at
    doi_raw = _clean_text(entry.findtext(f"{{{_ARXIV_NS}}}doi"), 300)
    doi_bare = _bare_doi(doi_raw)
    if doi_bare:
        doi_url = f"https://doi.org/{doi_bare}"
        paper["doi"] = doi_url
        ids = paper.get("ids")
        if isinstance(ids, dict):
            ids["doi"] = doi_url
        if not paper.get("url"):
            paper["url"] = doi_url
    journal_ref = _clean_text(entry.findtext(f"{{{_ARXIV_NS}}}journal_ref"), 500)
    if journal_ref:
        paper["venue"] = journal_ref
    comment = _clean_text(entry.findtext(f"{{{_ARXIV_NS}}}comment"), 500)
    if comment:
        paper["comment"] = comment
    subjects: list[str] = []
    primary_el = entry.find(f"{{{_ARXIV_NS}}}primary_category")
    if primary_el is not None:
        term = _clean_text(primary_el.get("term"), 100)
        if term:
            subjects.append(term)
    for cat in entry.findall(f"{{{_ATOM_NS}}}category"):
        term = _clean_text(cat.get("term"), 100)
        if term and term not in subjects:
            subjects.append(term)
    if subjects:
        paper["subjects"] = subjects[:20]
    pdf_url = ""
    landing = url
    for link in entry.findall(f"{{{_ATOM_NS}}}link"):
        href = _http_url(link.get("href"))
        if not href:
            continue
        title_attr = str(link.get("title") or "").lower()
        type_attr = str(link.get("type") or "").lower()
        rel_attr = str(link.get("rel") or "").lower()
        if not pdf_url and (
            title_attr == "pdf"
            or type_attr == "application/pdf"
            or (rel_attr == "related" and href.lower().endswith(".pdf"))
        ):
            pdf_url = href
        if not landing and rel_attr == "alternate" and type_attr in ("text/html", "application/xhtml+xml"):
            landing = href
    if pdf_url:
        paper["pdf_url"] = pdf_url
    if landing:
        paper["landing_page_url"] = landing
    if include_abstract:
        abstract = _clean_text(entry.findtext(f"{{{_ATOM_NS}}}summary"), MAX_ABSTRACT_CHARS)
        if abstract:
            paper["abstract"] = abstract
    return paper


def _parse_arxiv_feed(text: str, include_abstract: bool) -> tuple[list[dict[str, Any]], int | None]:
    cleaned = re.sub(r"<!DOCTYPE[^>]*>", "", text, flags=re.IGNORECASE)
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError:
        raise _invalid_response("arxiv") from None
    if root.tag.rsplit("}", 1)[-1].lower() != "feed":
        raise _invalid_response("arxiv")
    results: list[dict[str, Any]] = []
    for entry in root.findall(f"{{{_ATOM_NS}}}entry"):
        paper = _normalize_arxiv_entry(entry, include_abstract)
        if paper.get("title") or paper.get("id"):
            results.append(paper)
    total: int | None = None
    total_raw = root.findtext(f"{{{_OPENSEARCH_NS}}}totalResults")
    if isinstance(total_raw, str):
        try:
            total = _nonneg_int(int(total_raw.strip()))
        except ValueError:
            total = None
    return results, total


def _arxiv_search(
    query: str,
    count: int,
    page: int,
    year_from: int,
    year_to: int,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> tuple[list[dict[str, Any]], int | None]:
    safe_query = query.replace('"', " ").strip()
    search_query = f'all:"{safe_query}"'
    if year_from or year_to:
        start = f"{year_from:04d}01010000" if year_from else "199101010000"
        end = f"{year_to:04d}12312359" if year_to else "999912312359"
        search_query += f" AND submittedDate:[{start} TO {end}]"
    params: dict[str, Any] = {
        "search_query": search_query,
        "start": (page - 1) * count,
        "max_results": count,
        "sortBy": "submittedDate" if sort == "newest" else "relevance",
        "sortOrder": "descending",
    }
    text = _get_text("arxiv", ARXIV_API_URL, params, timeout)
    return _parse_arxiv_feed(text, include_abstract)


def _arxiv_work(identifier: str, include_abstract: bool, timeout: int) -> dict[str, Any]:
    bare = _bare_arxiv(identifier)
    if not bare:
        raise _invalid_response("arxiv")
    params: dict[str, Any] = {"id_list": bare, "max_results": 1}
    text = _get_text("arxiv", ARXIV_API_URL, params, timeout)
    results, _ = _parse_arxiv_feed(text, include_abstract)
    if not results:
        raise ScholarError("arxiv 学术接口未找到该作品", category="not_found", retryable=False, status=404)
    return results[0]


def _europepmc_date(item: dict[str, Any]) -> str:
    first = _clean_text(item.get("firstPublicationDate"), 30)
    if first:
        match = re.match(r"(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?", first)
        if match:
            if match.group(2) and match.group(3):
                return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
            if match.group(2):
                return f"{match.group(1)}-{match.group(2)}"
            return match.group(1)
    journal_info = item.get("journalInfo")
    if isinstance(journal_info, dict):
        year = _nonneg_int(journal_info.get("yearOfPublication"))
        month = _nonneg_int(journal_info.get("monthOfPublication"))
        day = _nonneg_int(journal_info.get("dayOfPublication"))
        if year and 1000 <= year <= 9999:
            if month and 1 <= month <= 12:
                if day and 1 <= day <= 31:
                    return f"{year:04d}-{month:02d}-{day:02d}"
                return f"{year:04d}-{month:02d}"
            return f"{year:04d}"
    pub_year = _nonneg_int(item.get("pubYear"))
    if pub_year and 1000 <= pub_year <= 9999:
        return f"{pub_year:04d}"
    return ""


def _europepmc_authors(item: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    author_list = item.get("authorList")
    raw_authors = author_list.get("author") if isinstance(author_list, dict) else None
    authors: list[dict[str, Any]] = []
    total = 0
    if isinstance(raw_authors, list):
        total = len(raw_authors)
        for raw in raw_authors[:MAX_AUTHORS]:
            if not isinstance(raw, dict):
                continue
            full_name = _clean_text(raw.get("fullName"), 300)
            collective = _clean_text(raw.get("collectiveName"), 300)
            first = _clean_text(raw.get("firstName"), 200)
            last = _clean_text(raw.get("lastName"), 200)
            name = full_name or collective or " ".join(part for part in (first, last) if part)
            if not name:
                continue
            row: dict[str, Any] = {"name": name}
            if first:
                row["given"] = first
            if last:
                row["family"] = last
            authors.append(row)
    if not authors:
        author_string = _clean_text(item.get("authorString"), 2000)
        if author_string:
            names = [part.strip() for part in author_string.split(",") if part.strip()]
            total = len(names)
            for name in names[:MAX_AUTHORS]:
                authors.append({"name": name[:300]})
    return authors, total


def _normalize_europepmc(item: dict[str, Any], include_abstract: bool) -> dict[str, Any]:
    epmc_source = _clean_text(item.get("source"), 20).upper()
    epmc_id = _clean_text(item.get("id"), 100)
    pmid = _clean_text(item.get("pmid"), 30)
    pmcid = _clean_text(item.get("pmcid"), 30).upper()
    if pmcid and not pmcid.startswith("PMC") and pmcid.isdigit():
        pmcid = "PMC" + pmcid
    doi_bare = _bare_doi(_clean_text(item.get("doi"), 300)) or _bare_doi(_clean_text(item.get("DOI"), 300))
    doi_url = f"https://doi.org/{doi_bare}" if doi_bare else ""
    epmc_url = ""
    if epmc_source and epmc_id:
        epmc_url = f"https://europepmc.org/article/{epmc_source}/{epmc_id}"
    elif epmc_id:
        epmc_url = f"https://europepmc.org/article/{epmc_id}"
    ids: dict[str, str] = {}
    if epmc_source and epmc_id:
        ids["europepmc"] = f"{epmc_source}/{epmc_id}"
    elif epmc_id:
        ids["europepmc"] = epmc_id
    if pmid:
        ids["pmid"] = pmid
    if pmcid:
        ids["pmcid"] = pmcid
    if doi_url:
        ids["doi"] = doi_url
    published = _europepmc_date(item)
    year: int | None = None
    if published:
        match = re.match(r"(\d{4})", published)
        if match:
            year = int(match.group(1))
    if year is None:
        pub_year = _nonneg_int(item.get("pubYear"))
        if pub_year and 1000 <= pub_year <= 9999:
            year = pub_year
    authors, authors_total = _europepmc_authors(item)
    is_retracted: bool | None = None
    raw_retracted = item.get("isRetracted")
    if isinstance(raw_retracted, str):
        if raw_retracted.strip().upper() == "Y":
            is_retracted = True
        elif raw_retracted.strip().upper() == "N":
            is_retracted = False
    elif isinstance(raw_retracted, bool):
        is_retracted = raw_retracted
    is_oa_flag = str(item.get("isOpenAccess") or "").strip().upper() == "Y"
    in_epmc = str(item.get("inEPMC") or "").strip().upper() == "Y"
    in_pmc = str(item.get("inPMC") or "").strip().upper() == "Y"
    fulltext_entries: list[tuple[str, str, bool]] = []
    ft_list = item.get("fullTextUrlList")
    raw_urls = ft_list.get("fullTextUrl") if isinstance(ft_list, dict) else None
    if isinstance(raw_urls, list):
        for raw in raw_urls:
            if not isinstance(raw, dict):
                continue
            url = _http_url(raw.get("url"))
            if not url:
                continue
            style = _clean_text(raw.get("documentStyle"), 30).lower()
            availability_code = _clean_text(raw.get("availabilityCode"), 20).upper()
            availability = _clean_text(raw.get("availability"), 80).lower()
            is_free = availability_code in ("OA", "F", "FREE") or "open" in availability or "free" in availability
            fulltext_entries.append((url, style, is_free))
    xml_url = ""
    landing = ""
    pdf_url = ""
    oa_url = ""
    for url, style, is_free in fulltext_entries:
        if style == "xml" and is_free and not xml_url:
            xml_url = url
        if style in ("html", "htm") and is_free and not landing:
            landing = url
        if style == "pdf" and is_free and not pdf_url:
            pdf_url = url
        if is_free and not oa_url:
            oa_url = url
    if not xml_url and is_oa_flag and pmcid:
        xml_url = f"{EUROPE_PMC_API_URL}/{pmcid}/fullTextXML"
    fulltext_available = is_oa_flag or in_epmc or in_pmc
    if not landing and fulltext_available:
        if in_pmc and pmcid:
            landing = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/"
        elif epmc_url:
            landing = epmc_url
    if not pdf_url and fulltext_available:
        pdf_url = _http_url(item.get("pdfUrl"))
    if not oa_url and is_oa_flag:
        oa_url = xml_url or landing or pdf_url
    journal_info = item.get("journalInfo")
    venue = ""
    if isinstance(journal_info, dict):
        journal = journal_info.get("journal")
        if isinstance(journal, dict):
            venue = _clean_text(journal.get("title"), 500)
    title = _clean_text(item.get("title"), 1000)
    paper: dict[str, Any] = {
        "id": doi_url or epmc_url or (f"https://europepmc.org/article/{pmcid}" if pmcid else ""),
        "source": "europepmc",
        "title": title,
        "url": doi_url or epmc_url or landing,
        "authors": authors,
        "authors_total": authors_total,
    }
    if doi_url:
        paper["doi"] = doi_url
    if ids:
        paper["ids"] = ids
    if pmid:
        paper["pmid"] = pmid
    if pmcid:
        paper["pmcid"] = pmcid
    if year is not None:
        paper["year"] = year
    if published:
        paper["published_at"] = published
    type_value = ""
    pub_types = item.get("pubTypeList")
    if isinstance(pub_types, dict):
        raw_types = pub_types.get("pubType")
        if isinstance(raw_types, list):
            for entry in raw_types:
                value = _clean_text(entry, 100)
                if value:
                    type_value = value
                    break
        elif isinstance(raw_types, str):
            type_value = _clean_text(raw_types, 100)
    if not type_value:
        type_value = _clean_text(item.get("pubType"), 100)
    if type_value:
        paper["type"] = type_value
    language = _clean_text(item.get("language"), 100)
    if language:
        paper["language"] = language
    if venue:
        paper["venue"] = venue
    cited = _nonneg_int(item.get("citedByCount"))
    if cited is not None:
        paper["cited_by_count"] = cited
    if is_retracted is not None:
        paper["is_retracted"] = is_retracted
    is_oa = is_oa_flag or in_epmc
    open_access: dict[str, Any] = {"is_oa": is_oa}
    if oa_url:
        open_access["oa_url"] = oa_url
    paper["open_access"] = open_access
    if xml_url:
        paper["fulltext_xml_url"] = xml_url
    if pdf_url:
        paper["pdf_url"] = pdf_url
    if landing:
        paper["landing_page_url"] = landing
    if is_oa:
        best: dict[str, Any] = {"is_oa": True}
        if pdf_url:
            best["pdf_url"] = pdf_url
        if landing:
            best["landing_page_url"] = landing
        paper["best_oa_location"] = best
    primary: dict[str, Any] = {}
    if landing:
        primary["landing_page_url"] = landing
    if venue:
        primary["venue"] = venue
    if primary:
        paper["primary_location"] = primary
    keywords: list[str] = []
    kw_list = item.get("keywordList")
    raw_kw = kw_list.get("keyword") if isinstance(kw_list, dict) else None
    if isinstance(raw_kw, list):
        for kw in raw_kw[:20]:
            value = _clean_text(kw, 200)
            if value and value not in keywords:
                keywords.append(value)
    if keywords:
        paper["subjects"] = keywords
    if include_abstract:
        abstract = _clean_text(item.get("abstractText"), MAX_ABSTRACT_CHARS)
        if abstract:
            paper["abstract"] = abstract
    return paper


def _europepmc_query(query: str, year_from: int, year_to: int, open_access_only: bool) -> str:
    parts = [f"({query})"]
    if year_from and year_to:
        parts.append(f"PUB_YEAR:[{year_from} TO {year_to}]")
    elif year_from:
        parts.append(f"PUB_YEAR:[{year_from} TO 9999]")
    elif year_to:
        parts.append(f"PUB_YEAR:[1000 TO {year_to}]")
    if open_access_only:
        parts.append("OPEN_ACCESS:y")
    return " AND ".join(parts)


def _europepmc_search(
    query: str,
    count: int,
    page: int,
    year_from: int,
    year_to: int,
    open_access_only: bool,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> tuple[list[dict[str, Any]], int | None]:
    params: dict[str, Any] = {
        "query": _europepmc_query(query, year_from, year_to, open_access_only),
        "format": "json",
        "resultType": "core",
        "pageSize": count,
        "page": page,
    }
    sort_value = {"cited": "CITED desc", "newest": "P_PDATE_D desc"}.get(sort)
    if sort_value:
        params["sort"] = sort_value
    payload = _get_json("europepmc", EUROPE_PMC_API_URL, "/search", params, timeout)
    result_list = payload.get("resultList")
    if not isinstance(result_list, dict):
        raise _invalid_response("europepmc")
    rows = result_list.get("result")
    if not isinstance(rows, list):
        raise _invalid_response("europepmc")
    results = [_normalize_europepmc(row, include_abstract) for row in rows if isinstance(row, dict)]
    return results, _nonneg_int(payload.get("hitCount"))


def _europepmc_work(identifier: str, include_abstract: bool, timeout: int) -> dict[str, Any]:
    kind, value = _europepmc_identifier(identifier)
    doi_bare = _bare_doi(identifier)
    if kind == "pmcid":
        query = f"PMCID:{value}"
    elif kind == "pmid":
        query = f"EXT_ID:{value} AND SRC:MED"
    elif doi_bare:
        query = f'DOI:"{doi_bare}"'
    else:
        raise _invalid_response("europepmc")
    params: dict[str, Any] = {"query": query, "format": "json", "resultType": "core", "pageSize": 1, "page": 1}
    payload = _get_json("europepmc", EUROPE_PMC_API_URL, "/search", params, timeout)
    result_list = payload.get("resultList")
    rows = result_list.get("result") if isinstance(result_list, dict) else None
    if not isinstance(rows, list):
        raise _invalid_response("europepmc")
    if not rows:
        raise ScholarError("europepmc 学术接口未找到该作品", category="not_found", retryable=False, status=404)
    row = rows[0]
    if not isinstance(row, dict):
        raise _invalid_response("europepmc")
    return _normalize_europepmc(row, include_abstract)


_SCHOLAR_CACHE: OrderedDict[tuple[Any, ...], tuple[float, dict[str, Any]]] = OrderedDict()
_SCHOLAR_COOLDOWNS: dict[str, tuple[float, ScholarError, dict[str, Any]]] = {}
_SCHOLAR_STATE_LOCK = threading.RLock()


def clear_scholar_cache() -> None:
    with _SCHOLAR_STATE_LOCK:
        _SCHOLAR_CACHE.clear()


def reset_scholar_state() -> None:
    with _SCHOLAR_STATE_LOCK:
        _SCHOLAR_CACHE.clear()
        _SCHOLAR_COOLDOWNS.clear()


def _cache_get(key: tuple[Any, ...]) -> dict[str, Any] | None:
    now = time.monotonic()
    with _SCHOLAR_STATE_LOCK:
        entry = _SCHOLAR_CACHE.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            _SCHOLAR_CACHE.pop(key, None)
            return None
        _SCHOLAR_CACHE.move_to_end(key)
        return copy.deepcopy(value)


def _cache_set(key: tuple[Any, ...], value: dict[str, Any]) -> None:
    now = time.monotonic()
    with _SCHOLAR_STATE_LOCK:
        expired = [k for k, (expires_at, _) in _SCHOLAR_CACHE.items() if expires_at <= now]
        for k in expired:
            _SCHOLAR_CACHE.pop(k, None)
        _SCHOLAR_CACHE[key] = (now + SCHOLAR_CACHE_TTL, copy.deepcopy(value))
        _SCHOLAR_CACHE.move_to_end(key)
        while len(_SCHOLAR_CACHE) > SCHOLAR_CACHE_MAX_ENTRIES:
            _SCHOLAR_CACHE.popitem(last=False)


def _cooldown_for(exc: ScholarError) -> float:
    category = exc.category or ""
    if category in ("client_error", "not_found", "invalid_identifier"):
        return 0.0
    if not exc.retryable and category not in (
        "rate_limit",
        "quota",
        "auth",
        "bot_wall",
        "server_error",
        "timeout",
        "network",
        "invalid_response",
    ):
        return 0.0
    try:
        seconds = float(
            cooldown_seconds_for(SimpleNamespace(retry_after=exc.retry_after_seconds), category=category or None)
        )
    except Exception:
        seconds = 0.0
    if seconds <= 0 and exc.retryable:
        seconds = 30.0
    if seconds <= 0:
        return 0.0
    return max(1.0, min(seconds, 3600.0))


def _cooldown_get(source: str) -> tuple[ScholarError, dict[str, Any]] | None:
    now = time.monotonic()
    with _SCHOLAR_STATE_LOCK:
        entry = _SCHOLAR_COOLDOWNS.get(source)
        if entry is None:
            return None
        expires_at, exc, payload = entry
        if expires_at <= now:
            _SCHOLAR_COOLDOWNS.pop(source, None)
            return None
        return exc, copy.deepcopy(payload)


def _cooldown_set(source: str, exc: ScholarError, payload: dict[str, Any]) -> None:
    seconds = _cooldown_for(exc)
    if seconds <= 0:
        return
    with _SCHOLAR_STATE_LOCK:
        _SCHOLAR_COOLDOWNS[source] = (time.monotonic() + seconds, exc, copy.deepcopy(payload))


def _normalize_title_key(title: object) -> str:
    text = _clean_text(title, 1000).lower()
    text = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _paper_arxiv_id(paper: dict[str, Any]) -> str:
    direct = paper.get("arxiv_id")
    if isinstance(direct, str):
        bare = _bare_arxiv(direct)
        if bare:
            return bare
    ids = paper.get("ids")
    if isinstance(ids, dict):
        for key in ("arxiv", "arXiv"):
            value = ids.get(key)
            if isinstance(value, str):
                bare = _bare_arxiv(value)
                if bare:
                    return bare
    for key in ("id", "url"):
        value = paper.get(key)
        if isinstance(value, str):
            bare = _bare_arxiv(value)
            if bare:
                return bare
    return ""


def _paper_doi(paper: dict[str, Any]) -> str:
    for key in ("doi", "id", "url"):
        value = paper.get(key)
        if isinstance(value, str):
            bare = _bare_doi(value)
            if bare:
                return bare.lower()
    ids = paper.get("ids")
    if isinstance(ids, dict):
        value = ids.get("doi")
        if isinstance(value, str):
            bare = _bare_doi(value)
            if bare:
                return bare.lower()
    return ""


def _paper_year(paper: dict[str, Any]) -> int | None:
    year = _nonneg_int(paper.get("year"))
    if year is not None and 1000 <= year <= 9999:
        return year
    published = paper.get("published_at")
    if isinstance(published, str):
        match = re.match(r"(\d{4})", published.strip())
        if match:
            parsed = int(match.group(1))
            if 1000 <= parsed <= 9999:
                return parsed
    return None


def _years_compatible(first: int | None, second: int | None) -> bool:
    if first is None or second is None:
        return False
    return abs(first - second) <= 1


def _merge_value(base: dict[str, Any], other: dict[str, Any]) -> None:
    for key, value in other.items():
        if key in ("source", "sources", "rrf_score", "source_ranks"):
            continue
        if key not in base or base[key] is None or base[key] == "" or base[key] == []:
            base[key] = copy.deepcopy(value)
            continue
        existing = base[key]
        if key == "ids" and isinstance(existing, dict) and isinstance(value, dict):
            for id_key, id_value in value.items():
                if id_key not in existing or not existing[id_key]:
                    existing[id_key] = copy.deepcopy(id_value)
        elif key == "open_access" and isinstance(existing, dict) and isinstance(value, dict):
            for oa_key, oa_value in value.items():
                if oa_key not in existing or existing[oa_key] in (None, ""):
                    existing[oa_key] = copy.deepcopy(oa_value)
        elif key in ("best_oa_location", "primary_location") and isinstance(existing, dict) and isinstance(value, dict):
            for loc_key, loc_value in value.items():
                if loc_key not in existing or existing[loc_key] in (None, "", []):
                    existing[loc_key] = copy.deepcopy(loc_value)
        elif key == "subjects" and isinstance(existing, list) and isinstance(value, list):
            for entry in value:
                if entry not in existing:
                    existing.append(copy.deepcopy(entry))
        elif key == "is_retracted" and isinstance(existing, bool) and isinstance(value, bool):
            if value and not existing:
                base[key] = True
        elif isinstance(existing, dict) and isinstance(value, dict):
            for sub_key, sub_value in value.items():
                if sub_key not in existing or existing[sub_key] in (None, "", []):
                    existing[sub_key] = copy.deepcopy(sub_value)


def _merge_scholar_results(source_rows: list[tuple[str, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for source, rows in source_rows:
        weight = SOURCE_WEIGHTS.get(source, 1.0)
        for rank, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            paper = copy.deepcopy(row)
            paper["source"] = paper.get("source") or source
            contribution = weight / (RRF_K + rank)
            arxiv_id = _paper_arxiv_id(paper)
            doi = _paper_doi(paper)
            title_key = _normalize_title_key(paper.get("title"))
            year = _paper_year(paper)
            match_index = -1
            for idx, entry in enumerate(merged):
                existing = entry["paper"]
                existing_arxiv = _paper_arxiv_id(existing)
                if arxiv_id and existing_arxiv and arxiv_id == existing_arxiv:
                    match_index = idx
                    break
                existing_doi = _paper_doi(existing)
                if doi and existing_doi and doi == existing_doi:
                    match_index = idx
                    break
                existing_title = _normalize_title_key(existing.get("title"))
                existing_year = _paper_year(existing)
                if (
                    title_key
                    and existing_title
                    and title_key == existing_title
                    and _years_compatible(year, existing_year)
                ):
                    match_index = idx
                    break
                if (
                    title_key
                    and existing_title
                    and min(len(title_key), len(existing_title)) >= SIMILAR_TITLE_MIN_LENGTH
                    and _years_compatible(year, existing_year)
                    and difflib.SequenceMatcher(None, title_key, existing_title).ratio() >= SIMILAR_TITLE_THRESHOLD
                ):
                    match_index = idx
                    break
            if match_index >= 0:
                entry = merged[match_index]
                existing = entry["paper"]
                existing_priority = _SOURCE_METADATA_PRIORITY.get(str(existing.get("source") or ""), 0)
                incoming_priority = _SOURCE_METADATA_PRIORITY.get(str(paper.get("source") or source), 0)
                if incoming_priority > existing_priority:
                    _merge_value(paper, existing)
                    entry["paper"] = paper
                else:
                    _merge_value(existing, paper)
                entry["score"] += contribution
                if source not in entry["sources"]:
                    entry["sources"].append(source)
                entry["source_ranks"].setdefault(source, rank)
            else:
                merged.append(
                    {"paper": paper, "score": contribution, "sources": [source], "source_ranks": {source: rank}}
                )
    finalized: list[dict[str, Any]] = []
    for entry in merged:
        paper = entry["paper"]
        paper["sources"] = list(entry["sources"])
        paper["source_ranks"] = dict(entry["source_ranks"])
        paper["rrf_score"] = round(entry["score"], 10)
        finalized.append(paper)
    finalized.sort(
        key=lambda item: (
            -float(item.get("rrf_score", 0.0)),
            -len(item.get("sources") or []),
            -_SOURCE_METADATA_PRIORITY.get(str(item.get("source") or ""), 0),
            _normalize_title_key(item.get("title")),
            str(item.get("id") or ""),
        )
    )
    return finalized


def _oa_relation_subject(identifier: str, timeout: int) -> tuple[dict[str, Any], dict[str, Any]]:
    raw = _oa_resolve(identifier, timeout)
    paper = _normalize_openalex(raw, False)
    return raw, {"id": paper.get("id", ""), "title": paper.get("title", ""), "doi": paper.get("doi", "")}


def _oa_citations(
    identifier: str,
    count: int,
    page: int,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], int | None]:
    raw, subject = _oa_relation_subject(identifier, timeout)
    short = _short_openalex(raw.get("id"))
    if not short:
        raise _invalid_response("openalex")
    params = _oa_params(_OA_WORK_FIELDS, include_abstract)
    params.update({"filter": f"cites:{short}", "page": page, "per-page": count})
    sort_value = {"cited": "cited_by_count:desc", "newest": "publication_date:desc"}.get(sort)
    if sort_value:
        params["sort"] = sort_value
    payload = _get_json("openalex", OPENALEX_API_URL, "/works", params, timeout)
    rows = payload.get("results")
    if not isinstance(rows, list):
        raise _invalid_response("openalex")
    results = [_normalize_openalex(row, include_abstract) for row in rows if isinstance(row, dict)]
    meta = payload.get("meta")
    total = _nonneg_int(meta.get("count")) if isinstance(meta, dict) else None
    return subject, results, total


def _oa_references(
    identifier: str,
    count: int,
    page: int,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    raw, subject = _oa_relation_subject(identifier, timeout)
    all_refs: list[str] = []
    refs_raw = raw.get("referenced_works")
    if isinstance(refs_raw, list):
        for ref in refs_raw:
            short = _short_openalex(ref)
            if short and short not in all_refs:
                all_refs.append(short)
    total = len(all_refs)
    start = (page - 1) * count
    batch = all_refs[start : start + count]
    if not batch:
        return subject, [], total
    params = _oa_params(_OA_WORK_FIELDS, include_abstract)
    params.update({"filter": "openalex_id:" + "|".join(batch), "per-page": len(batch), "page": 1})
    sort_value = {"cited": "cited_by_count:desc", "newest": "publication_date:desc"}.get(sort)
    if sort_value:
        params["sort"] = sort_value
    payload = _get_json("openalex", OPENALEX_API_URL, "/works", params, timeout)
    rows = payload.get("results")
    if not isinstance(rows, list):
        raise _invalid_response("openalex")
    by_id: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        paper = _normalize_openalex(row, include_abstract)
        short = _short_openalex(paper.get("id"))
        if short:
            by_id[short] = paper
    return subject, [by_id[short] for short in batch if short in by_id], total


def _has_more(total: int | None, page: int, count: int, returned: int) -> bool:
    if total is not None:
        return page * count < total
    return returned >= count


def _fulltext_candidates(paper: dict[str, Any]) -> list[tuple[str, str]]:
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(value: object, kind: str) -> None:
        url = _http_url(value)
        if url and url not in seen:
            seen.add(url)
            candidates.append((url, kind))

    add(paper.get("fulltext_xml_url"), "fulltext_xml")
    if paper.get("source") == "openalex":
        best = paper.get("best_oa_location")
        primary = paper.get("primary_location")
        oa = paper.get("open_access")
        if isinstance(best, dict):
            add(best.get("pdf_url"), "oa_pdf")
        if isinstance(oa, dict):
            add(oa.get("oa_url"), "oa_url")
        if isinstance(best, dict):
            add(best.get("landing_page_url"), "oa_landing")
        if isinstance(primary, dict):
            add(primary.get("pdf_url"), "oa_pdf")
            add(primary.get("landing_page_url"), "oa_landing")
    elif paper.get("source") == "crossref":
        add(paper.get("pdf_url"), "publisher_pdf")
        add(paper.get("landing_page_url"), "publisher_landing")
    elif paper.get("source") == "europepmc":
        add(paper.get("landing_page_url"), "epmc_landing")
        add(paper.get("pdf_url"), "epmc_pdf")
        oa = paper.get("open_access")
        if isinstance(oa, dict):
            add(oa.get("oa_url"), "epmc_oa_url")
    elif paper.get("source") == "arxiv":
        add(paper.get("landing_page_url"), "arxiv_landing")
        add(paper.get("pdf_url"), "arxiv_pdf")
    return candidates[:MAX_FULLTEXT_CANDIDATES]


_JATS_DROP_TAGS = {"ref-list", "back", "fn-group", "author-notes", "ack", "glossary", "app-group", "notes"}
_JATS_BLOCK_TAGS = {
    "p",
    "title",
    "sec",
    "abstract",
    "label",
    "list-item",
    "tr",
    "div",
    "caption",
    "td",
    "th",
    "li",
    "table-wrap",
    "fig",
    "article-title",
    "kwd-group",
    "body",
    "front",
}


def _strip_jats_element(element: ET.Element) -> None:
    # 显式栈遍历：恶意/异常的深层嵌套不能触发 Python 递归上限。
    stack: list[ET.Element] = [element]
    while stack:
        current = stack.pop()
        for child in list(current):
            tag = child.tag.rsplit("}", 1)[-1].lower() if isinstance(child.tag, str) else ""
            if tag in _JATS_DROP_TAGS:
                current.remove(child)
            else:
                stack.append(child)


def _jats_walk(element: ET.Element, parts: list[str]) -> None:
    # 与递归前序输出保持一致（进入块级标签换行、text、子节点、tail、退出换行），
    # 但使用显式栈，避免深嵌套 XML 触发 RecursionError。
    stack: list[tuple[bool, ET.Element | str]] = [(False, element)]
    while stack:
        is_text, payload = stack.pop()
        if is_text:
            parts.append(str(payload))
            continue
        current = payload
        if not isinstance(current, ET.Element):
            continue
        tag = current.tag.rsplit("}", 1)[-1].lower() if isinstance(current.tag, str) else ""
        block = tag in _JATS_BLOCK_TAGS
        if block:
            parts.append("\n")
        if current.text:
            parts.append(current.text)
        if block:
            stack.append((True, "\n"))
        for child in reversed(list(current)):
            if child.tail:
                stack.append((True, child.tail))
            stack.append((False, child))


def _jats_to_text(value: str) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw:
        return ""
    cleaned = re.sub(r"<!DOCTYPE\b[^>\[]*(?:\[[^\]]*\])?[^>]*>", "", raw, flags=re.IGNORECASE | re.DOTALL)
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError:
        cleaned = re.sub(
            r"<(ref-list|back|fn-group|author-notes|ack|glossary|app-group)\b[^>]*>.*?</\1>",
            "",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        )
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        text = html.unescape(cleaned)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
        return "\n".join(line for line in lines if line).strip()
    _strip_jats_element(root)
    parts: list[str] = []
    _jats_walk(root, parts)
    text = html.unescape("".join(parts))
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _failure_payload(exc: ScholarError, source: str) -> dict[str, Any]:
    data: dict[str, Any] = {"source": source, "error_code": exc.code}
    if exc.category:
        data["category"] = exc.category
    if exc.retryable:
        data["retryable"] = True
    if exc.status:
        data["upstream_status"] = exc.status
    if exc.retry_after_seconds is not None:
        data["retry_after_seconds"] = exc.retry_after_seconds
    if exc.provider_code:
        data["provider_code"] = exc.provider_code
    return data


def _error_result(exc: ScholarError, action: str, source: str, failures: list[dict[str, Any]]) -> dict[str, Any]:
    data = _failure_payload(exc, source)
    data.update({"success": False, "action": action, "error": str(exc)})
    if len(failures) > 1:
        data["source_failures"] = failures
    return data


def _run_fulltext(
    source: str,
    identifier: str,
    include_abstract: bool,
    fetcher: ScholarFetcher,
    fetch_mode: str,
    timeout: int,
    max_chars: int,
    content_query: str,
    max_tokens: int,
) -> dict[str, Any]:
    if source == "crossref":
        paper = _crossref_work(_bare_doi(identifier), include_abstract, timeout)
    elif source == "arxiv":
        paper = _arxiv_work(identifier, include_abstract, timeout)
    elif source == "europepmc":
        paper = _europepmc_work(identifier, include_abstract, timeout)
    else:
        paper = _oa_work(identifier, include_abstract, timeout)
    candidates = _fulltext_candidates(paper)
    if not candidates:
        return {
            "success": False,
            "action": "fulltext",
            "source": source,
            "identifier": identifier,
            "paper": paper,
            "error": "未找到可用的开放获取全文候选",
            "error_code": "NO_OPEN_ACCESS",
            "attempts": [],
        }
    attempts: list[dict[str, Any]] = []
    for url, kind in candidates:
        attempt: dict[str, Any] = {"url": url, "kind": kind, "success": False}
        # JATS XML 必须先完整清洗（去掉 ref-list/back 等）再截断；若让抓取器先按
        # max_chars/查询词裁剪，会切碎 XML 并让后备正则清洗漏掉参考文献，甚至把
        # 参考文本当成正文返回。因此 XML 候选始终不截断、不做查询筛选地抓取，
        # 清洗后再在下方应用同一套查询筛选与字符/token 预算。
        is_xml_candidate = kind == "fulltext_xml"
        fetch_query = "" if is_xml_candidate else content_query
        fetch_max_chars = 0 if is_xml_candidate else max_chars
        fetch_max_tokens = 0 if is_xml_candidate else max_tokens
        try:
            fetched = fetcher(url, fetch_mode, timeout, fetch_query, fetch_max_chars, fetch_max_tokens)
        except Exception as exc:  # noqa: BLE001 - 单候选异常不应中断其余候选，也不回显异常文本
            attempt["error_code"] = "FETCH_EXCEPTION"
            attempt["error"] = type(exc).__name__
            attempts.append(attempt)
            continue
        if isinstance(fetched, dict) and fetched.get("success") is True:
            attempt["success"] = True
            attempts.append(attempt)
            result = dict(fetched)
            if kind == "fulltext_xml" or str(result.get("format") or "").lower() in ("xml", "jats"):
                content = result.get("content")
                if isinstance(content, str):
                    cleaned_content = _jats_to_text(content)
                    result["content"] = cleaned_content
                    result["format"] = "text"
                    result["jats_cleaned"] = True
                    # 清洗后的纯文本再按用户查询/预算裁剪；与 smart3w_fetch 的
                    # _finalize_fetch_result 语义保持一致（max_tokens 按 4 字符≈1 token）。
                    effective_limit = max_chars
                    if max_tokens > 0:
                        token_limit = max_tokens * 4
                        effective_limit = min(max_chars, token_limit) if max_chars > 0 else token_limit
                    if content_query:
                        filtered, stats = filter_content(cleaned_content, content_query, max_chars=effective_limit)
                        result["content"] = filtered
                        result["original_length"] = len(cleaned_content)
                        result["filter"] = {"query": content_query, **stats}
                    result = apply_window(result, 0, effective_limit if effective_limit else max_chars)
                    result["chars"] = len(str(result.get("content") or ""))
            result.update(
                {
                    "success": True,
                    "action": "fulltext",
                    "source": source,
                    "identifier": identifier,
                    "paper": paper,
                    "fulltext_url": url,
                    "fulltext_kind": kind,
                    "attempts": attempts,
                }
            )
            return result
        error_code = fetched.get("error_code") if isinstance(fetched, dict) else ""
        error = fetched.get("error") if isinstance(fetched, dict) else ""
        attempt["error_code"] = error_code if isinstance(error_code, str) and error_code else "FETCH_FAILED"
        if isinstance(error, str) and error:
            attempt["error"] = error[:500]
        attempts.append(attempt)
    return {
        "success": False,
        "action": "fulltext",
        "source": source,
        "identifier": identifier,
        "paper": paper,
        "error": "开放获取全文候选均抓取失败",
        "error_code": "FULLTEXT_FETCH_FAILED",
        "attempts": attempts,
    }


def _search_one_source(
    source: str,
    query: str,
    count: int,
    page: int,
    year_from: int,
    year_to: int,
    open_access_only: bool,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> tuple[list[dict[str, Any]], int | None]:
    if source == "openalex":
        return _oa_search(query, count, page, year_from, year_to, open_access_only, sort, include_abstract, timeout)
    if source == "crossref":
        return _crossref_search(query, count, page, year_from, year_to, sort, include_abstract, timeout)
    if source == "arxiv":
        return _arxiv_search(query, count, page, year_from, year_to, sort, include_abstract, timeout)
    if source == "europepmc":
        return _europepmc_search(
            query, count, page, year_from, year_to, open_access_only, sort, include_abstract, timeout
        )
    raise _invalid_response(source)


def _search_cache_key(
    query: str,
    source_arg: str,
    sources: list[str],
    count: int,
    page: int,
    year_from: int,
    year_to: int,
    open_access_only: bool,
    sort: str,
    include_abstract: bool,
) -> tuple[Any, ...]:
    return (
        query,
        source_arg,
        tuple(sources),
        count,
        page,
        year_from,
        year_to,
        open_access_only,
        sort,
        include_abstract,
    )


def _run_search(
    query: str,
    source_arg: str,
    sources: list[str],
    count: int,
    page: int,
    year_from: int,
    year_to: int,
    open_access_only: bool,
    sort: str,
    include_abstract: bool,
    timeout: int,
) -> dict[str, Any]:
    cache_key = _search_cache_key(
        query, source_arg, sources, count, page, year_from, year_to, open_access_only, sort, include_abstract
    )
    cached = _cache_get(cache_key)
    if cached is not None:
        coverage = cached.get("coverage")
        if isinstance(coverage, dict):
            coverage["cached"] = True
        return cached
    use_cooldown = len(sources) > 1
    queried: list[str] = []
    skipped: list[str] = []
    failed_sources: list[str] = []
    failure_by_source: dict[str, dict[str, Any]] = {}
    source_rows: list[tuple[str, list[dict[str, Any]]]] = []
    source_totals: dict[str, int] = {}
    has_more = False
    last_error: ScholarError | None = None
    for candidate_source in sources:
        if use_cooldown:
            cooling = _cooldown_get(candidate_source)
            if cooling is not None:
                exc, payload = cooling
                skipped.append(candidate_source)
                failure_by_source[candidate_source] = payload
                last_error = exc
                continue
        queried.append(candidate_source)
        try:
            results, source_total = _search_one_source(
                candidate_source,
                query,
                count,
                page,
                year_from,
                year_to,
                open_access_only,
                sort,
                include_abstract,
                timeout,
            )
        except ScholarError as exc:
            payload = _failure_payload(exc, candidate_source)
            failure_by_source[candidate_source] = payload
            failed_sources.append(candidate_source)
            last_error = exc
            _cooldown_set(candidate_source, exc, payload)
            continue
        source_rows.append((candidate_source, results))
        if source_total is not None:
            source_totals[candidate_source] = source_total
        if _has_more(source_total, page, count, len(results)):
            has_more = True
    ordered_failures = [failure_by_source[src] for src in sources if src in failure_by_source]
    if not source_rows:
        if last_error is None:
            last_error = ScholarError("学术检索没有可用的来源", category="unknown")
        error = _error_result(last_error, "search", sources[-1], ordered_failures)
        error["coverage"] = {
            "queried": queried,
            "failed": failed_sources,
            "skipped": skipped,
            "cached": False,
        }
        return error
    merged = _merge_scholar_results(source_rows)
    if len(merged) > count:
        has_more = True
    trimmed = merged[:count]
    contributing: list[str] = []
    for src, rows in source_rows:
        if rows and src not in contributing:
            contributing.append(src)
    if len(contributing) == 1:
        primary_source = contributing[0]
    elif contributing:
        primary_source = "auto"
    else:
        primary_source = source_arg if source_arg != "auto" else "auto"
    total_results: int | None
    if len(sources) == 1:
        total_results = source_totals.get(sources[0])
    elif source_totals:
        total_results = sum(source_totals.values())
    else:
        total_results = None
    result: dict[str, Any] = {
        "success": True,
        "action": "search",
        "source": primary_source,
        "query": query,
        "page": page,
        "count": count,
        "returned": len(trimmed),
        "has_more": has_more,
        "results": trimmed,
        "coverage": {
            "queried": queried,
            "failed": failed_sources,
            "skipped": skipped,
            "cached": False,
        },
    }
    if len(contributing) > 1:
        result["sources"] = contributing
    if total_results is not None:
        result["total_results"] = total_results
    if ordered_failures:
        result["source_failures"] = ordered_failures
    _cache_set(cache_key, result)
    return result


def scholar_action(
    action: str = "search",
    query: str = "",
    identifier: str = "",
    source: str = "auto",
    count: int = 10,
    page: int = 1,
    year_from: int = 0,
    year_to: int = 0,
    open_access_only: bool = False,
    sort: str = "relevance",
    include_abstract: bool = True,
    fetch_mode: str = "smart",
    timeout: int = 20,
    max_chars: int = 20000,
    content_query: str = "",
    max_tokens: int = 0,
    fetcher: ScholarFetcher | None = None,
) -> dict[str, Any]:
    """执行学术检索/作品/引用/参考文献/开放全文抓取；参数与返回均为普通 dict。"""
    if not isinstance(action, str) or action not in SCHOLAR_ACTIONS:
        return _argument_error(f"action 必须是: {', '.join(SCHOLAR_ACTIONS)}", action)
    for name, value in (
        ("query", query),
        ("identifier", identifier),
        ("source", source),
        ("sort", sort),
        ("fetch_mode", fetch_mode),
        ("content_query", content_query),
    ):
        if not isinstance(value, str):
            return _argument_error(f"{name} 必须是字符串", action)
    if source not in SCHOLAR_SOURCES:
        return _argument_error(f"source 必须是: {', '.join(SCHOLAR_SOURCES)}", action)
    if sort not in SCHOLAR_SORTS:
        return _argument_error(f"sort 必须是: {', '.join(SCHOLAR_SORTS)}", action)
    if fetch_mode not in SCHOLAR_FETCH_MODES:
        return _argument_error(f"fetch_mode 必须是: {', '.join(SCHOLAR_FETCH_MODES)}", action)
    if not isinstance(open_access_only, bool) or not isinstance(include_abstract, bool):
        return _argument_error("open_access_only 与 include_abstract 必须是布尔值", action)
    if not _is_int(count) or not 1 <= count <= MAX_SCHOLAR_COUNT:
        return _argument_error(f"count 必须是 1-{MAX_SCHOLAR_COUNT} 的整数", action)
    if not _is_int(page) or not 1 <= page <= MAX_SCHOLAR_PAGE:
        return _argument_error(f"page 必须是 1-{MAX_SCHOLAR_PAGE} 的整数", action)
    if not _is_int(timeout) or not 1 <= timeout <= 120:
        return _argument_error("timeout 必须是 1-120 的整数（秒）", action)
    if not _is_int(max_chars) or not 0 <= max_chars <= 200000:
        return _argument_error("max_chars 必须是 0-200000 的整数", action)
    if not _is_int(max_tokens) or not 0 <= max_tokens <= 200000:
        return _argument_error("max_tokens 必须是 0-200000 的整数", action)
    for name, year in (("year_from", year_from), ("year_to", year_to)):
        if not _is_int(year) or (year != 0 and not 1000 <= year <= 9999):
            return _argument_error(f"{name} 必须是 0（不限）或 1000-9999 的年份", action)
    if year_from and year_to and year_from > year_to:
        return _argument_error("year_from 不能大于 year_to", action)
    query = query.strip()
    identifier = identifier.strip()
    content_query = content_query.strip()
    if action == "search" and (not query or len(query) > 500):
        return _argument_error("search 需要 1-500 字符的 query", action)
    if len(content_query) > 500:
        return _argument_error("content_query 长度不能超过 500 字符", action)
    kind = ""
    if action != "search":
        if not identifier or len(identifier) > 500:
            return _argument_error(
                f"{action} 需要 1-500 字符的 identifier（DOI、OpenAlex Work ID、arXiv ID、PMID 或 PMCID）", action
            )
        kind = _identifier_kind(identifier)
        if not kind:
            return _argument_error("identifier 必须是 DOI、OpenAlex Work ID、arXiv ID、PMID 或 PMCID", action)
        if source == "crossref" and (action in ("citations", "references") or kind != "doi"):
            return _argument_error(
                "Crossref 仅支持学术检索、DOI 作品和显式 Crossref 全文；引用/参考文献请用 OpenAlex 或 auto", action
            )
        if source == "arxiv" and (action in ("citations", "references") or kind != "arxiv"):
            return _argument_error(
                "arXiv 仅支持 arXiv ID 的作品/全文和学术检索；引用/参考文献请用 OpenAlex 或 auto", action
            )
        if source == "europepmc" and (action in ("citations", "references") or kind not in ("europepmc", "doi")):
            return _argument_error(
                "Europe PMC 支持 DOI、PMID 或 PMCID 的作品/全文和学术检索；引用/参考文献请用 OpenAlex 或 auto", action
            )
        if source == "openalex" and kind not in ("openalex", "doi"):
            return _argument_error("OpenAlex 仅支持 DOI 或 OpenAlex Work ID", action)
        if source == "auto" and action in ("citations", "references") and kind not in ("openalex", "doi"):
            return _argument_error("引用/参考文献仅支持 DOI 或 OpenAlex Work ID", action)
    if open_access_only and source == "crossref":
        return _argument_error("Crossref 不提供可靠的开放获取筛选，请用 source=auto 或 openalex", action)
    if action == "fulltext" and fetcher is None:
        return {
            "success": False,
            "action": action,
            "error": "当前调用未提供网页抓取器",
            "error_code": "FETCH_UNAVAILABLE",
        }
    if action == "search":
        sources = _route_search_sources(query, open_access_only, source)
        return _run_search(
            query,
            source,
            sources,
            count,
            page,
            year_from,
            year_to,
            open_access_only,
            sort,
            include_abstract,
            timeout,
        )
    if action in ("citations", "references"):
        sources = ["openalex"]
    elif action == "fulltext":
        # auto 只查开放获取元数据，不把付费出版社落地页当成开放全文。
        if source == "auto":
            if kind == "arxiv":
                sources = ["arxiv"]
            elif kind == "europepmc":
                sources = ["europepmc"]
            else:
                sources = ["openalex"]
        else:
            sources = [source]
    elif action == "work":
        if source != "auto":
            sources = [source]
        elif kind == "openalex":
            sources = ["openalex"]
        elif kind == "arxiv":
            sources = ["arxiv"]
        elif kind == "europepmc":
            sources = ["europepmc"]
        elif open_access_only:
            sources = ["openalex"]
        else:
            sources = ["openalex", "crossref"]
    else:
        sources = [source] if source != "auto" else ["openalex"]
    failures: list[dict[str, Any]] = []
    last_error: ScholarError | None = None
    for candidate_source in sources:
        try:
            if action == "work":
                if candidate_source == "crossref":
                    paper = _crossref_work(_bare_doi(identifier), include_abstract, timeout)
                elif candidate_source == "arxiv":
                    paper = _arxiv_work(identifier, include_abstract, timeout)
                elif candidate_source == "europepmc":
                    paper = _europepmc_work(identifier, include_abstract, timeout)
                else:
                    paper = _oa_work(identifier, include_abstract, timeout)
                work_result: dict[str, Any] = {
                    "success": True,
                    "action": action,
                    "source": candidate_source,
                    "identifier": identifier,
                    "paper": paper,
                }
                if failures:
                    work_result["source_failures"] = failures
                return work_result
            if action == "fulltext":
                assert fetcher is not None
                fulltext_result = _run_fulltext(
                    candidate_source,
                    identifier,
                    include_abstract,
                    fetcher,
                    fetch_mode,
                    timeout,
                    max_chars,
                    content_query,
                    max_tokens,
                )
                if failures:
                    fulltext_result["source_failures"] = failures
                return fulltext_result
            if action == "citations":
                subject, results, total = _oa_citations(identifier, count, page, sort, include_abstract, timeout)
                relation = "cited_by"
            else:
                subject, results, total = _oa_references(identifier, count, page, sort, include_abstract, timeout)
                relation = "references"
            result = {
                "success": True,
                "action": action,
                "source": "openalex",
                "identifier": identifier,
                "subject": subject,
                "relation": relation,
                "page": page,
                "count": count,
                "returned": len(results),
                "has_more": _has_more(total, page, count, len(results)),
                "results": results,
            }
            if total is not None:
                result["total_results"] = total
            return result
        except ScholarError as exc:
            failures.append(_failure_payload(exc, candidate_source))
            last_error = exc
            continue
    assert last_error is not None
    return _error_result(last_error, action, sources[-1], failures)


__all__ = [
    "OPENALEX_API_URL",
    "CROSSREF_API_URL",
    "ARXIV_API_URL",
    "EUROPE_PMC_API_URL",
    "OPENALEX_KEY_ENVS",
    "ScholarError",
    "SCHOLAR_ACTIONS",
    "SCHOLAR_SOURCES",
    "SCHOLAR_SORTS",
    "SCHOLAR_FETCH_MODES",
    "RRF_K",
    "SOURCE_WEIGHTS",
    "SCHOLAR_CACHE_TTL",
    "SCHOLAR_CACHE_MAX_ENTRIES",
    "MAX_FULLTEXT_CANDIDATES",
    "clear_scholar_cache",
    "reset_scholar_state",
    "scholar_action",
]
