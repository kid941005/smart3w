"""学术检索与开放获取全文：OpenAlex + Crossref。

只读公开元数据 API；不改动 Smart3W 通用网页搜索 provider 链。所有返回字段为
白名单干净 JSON，绝不回显 API key 或上游原始错误体。
"""

from __future__ import annotations

import html
import os
import re
import urllib.parse
from typing import Any, Callable, TypeGuard

from smart3w_provider_health import classify_provider_error, parse_retry_after
from smart3w_search_providers import ProviderError, _request_json
from smart3w_version import __version__

OPENALEX_API_URL = "https://api.openalex.org"
CROSSREF_API_URL = "https://api.crossref.org"
OPENALEX_KEY_ENVS = ("SMART3W_OPENALEX_API_KEY", "OPENALEX_API_KEY")
SCHOLAR_ACTIONS = ("search", "work", "citations", "references", "fulltext")
SCHOLAR_SOURCES = ("auto", "openalex", "crossref")
SCHOLAR_SORTS = ("relevance", "cited", "newest")
SCHOLAR_FETCH_MODES = ("smart", "get", "fetch", "stealthy")
MAX_SCHOLAR_COUNT = 25
MAX_SCHOLAR_PAGE = 50
MAX_ABSTRACT_CHARS = 4000
MAX_AUTHORS = 100
MAX_FULLTEXT_CANDIDATES = 3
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
    return ""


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
    return candidates[:MAX_FULLTEXT_CANDIDATES]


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
        try:
            fetched = fetcher(url, fetch_mode, timeout, content_query, max_chars, max_tokens)
        except Exception as exc:  # noqa: BLE001 - 单候选异常不应中断其余候选，也不回显异常文本
            attempt["error_code"] = "FETCH_EXCEPTION"
            attempt["error"] = type(exc).__name__
            attempts.append(attempt)
            continue
        if isinstance(fetched, dict) and fetched.get("success") is True:
            attempt["success"] = True
            attempts.append(attempt)
            result = dict(fetched)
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
            return _argument_error(f"{action} 需要 1-500 字符的 identifier（DOI 或 OpenAlex Work ID）", action)
        kind = _identifier_kind(identifier)
        if not kind:
            return _argument_error("identifier 必须是 DOI 或 OpenAlex Work ID（如 W2919115771）", action)
        if source == "crossref" and (action in ("citations", "references") or kind != "doi"):
            return _argument_error(
                "Crossref 仅支持学术检索、DOI 作品和显式 Crossref 全文；引用/参考文献请用 OpenAlex 或 auto", action
            )
    if open_access_only and source == "crossref":
        return _argument_error("Crossref 不提供可靠的开放获取筛选，请用 source=auto 或 openalex", action)
    if action == "fulltext" and fetcher is None:
        return {
            "success": False,
            "action": action,
            "error": "当前调用未提供网页抓取器",
            "error_code": "FETCH_UNAVAILABLE",
        }
    if action in ("citations", "references"):
        sources = ["openalex"]
    elif action == "fulltext":
        # auto 只查开放获取元数据，不把付费出版社落地页当成开放全文。
        sources = ["crossref"] if source == "crossref" else ["openalex"]
    elif source == "openalex":
        sources = ["openalex"]
    elif source == "crossref":
        sources = ["crossref"]
    elif open_access_only or (action != "search" and kind == "openalex"):
        sources = ["openalex"]
    else:
        sources = ["openalex", "crossref"]
    failures: list[dict[str, Any]] = []
    last_error: ScholarError | None = None
    for candidate_source in sources:
        try:
            if action == "search":
                if candidate_source == "openalex":
                    results, total = _oa_search(
                        query, count, page, year_from, year_to, open_access_only, sort, include_abstract, timeout
                    )
                else:
                    results, total = _crossref_search(
                        query, count, page, year_from, year_to, sort, include_abstract, timeout
                    )
                result: dict[str, Any] = {
                    "success": True,
                    "action": action,
                    "source": candidate_source,
                    "query": query,
                    "page": page,
                    "count": count,
                    "returned": len(results),
                    "has_more": _has_more(total, page, count, len(results)),
                    "results": results,
                }
                if total is not None:
                    result["total_results"] = total
                if failures:
                    result["source_failures"] = failures
                return result
            if action == "work":
                paper = (
                    _crossref_work(_bare_doi(identifier), include_abstract, timeout)
                    if candidate_source == "crossref"
                    else _oa_work(identifier, include_abstract, timeout)
                )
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
    "OPENALEX_KEY_ENVS",
    "ScholarError",
    "SCHOLAR_ACTIONS",
    "SCHOLAR_SOURCES",
    "SCHOLAR_SORTS",
    "SCHOLAR_FETCH_MODES",
    "MAX_FULLTEXT_CANDIDATES",
    "scholar_action",
]
