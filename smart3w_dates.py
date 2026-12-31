"""网页发布时间提取与归一化。

只识别页面显式声明的发布时间（JSON-LD / meta / time），不做猜测：
- JSON-LD: datePublished / dateCreated / uploadDate / publicationDate
- meta: article:published_time / pubdate / date / dc.date.issued / citation_publication_date 等
- HTML time[datetime]（优先 itemprop/class/id 含 publish/date 的节点）

返回 published_at 与 published_at_source；无法识别时返回空对象，绝不编造。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

_MAX_HTML_CHARS = 2_000_000

_META_KEYS = (
    "article:published_time",
    "article:published",
    "og:published_time",
    "published_time",
    "publishdate",
    "publish-date",
    "publication-date",
    "pubdate",
    "datepublished",
    "dc.date.issued",
    "dcterms.issued",
    "citation_publication_date",
    "citation_date",
    "release_date",
    "date",
)

_JSON_KEYS = ("datepublished", "datecreated", "uploaddate", "publicationdate", "releasedate")
_DATE_ONLY_RE = re.compile(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$")
_CHINESE_DATE_RE = re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?$")
# Search titles occasionally carry the publication date even when the provider
# does not expose a machine-readable date.  Only complete, calendar-valid dates
# are accepted (the ranges below deliberately exclude versions such as 1.2.3
# and arbitrary digit runs inside identifiers).
_TITLE_DATE_PATTERNS = (
    re.compile(r"(?<!\d)((?:19|20)\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)"),
    re.compile(r"(?<!\d)((?:19|20)\d{2})年(\d{1,2})月(\d{1,2})日"),
)


def published_at_from_title(title: Any) -> tuple[str, str] | None:
    """Extract an explicit calendar date from a result title.

    Returns ``(normalized_date, "title")`` or ``None``.  This is intentionally
    narrower than page metadata extraction: relative dates (``昨天``), ambiguity
    and invented dates are not guessed.  Callers retain any provider-supplied
    ``published_at`` and use this only as a fallback.
    """
    if not isinstance(title, str) or not title.strip():
        return None
    for pattern in _TITLE_DATE_PATTERNS:
        for match in pattern.finditer(title[:500]):
            year, month, day = match.groups()
            normalized = normalize_published_at(f"{int(year):04d}-{int(month):02d}-{int(day):02d}")
            if normalized:
                return normalized, "title"
    return None


def _format_datetime(dt: datetime, date_only: bool = False) -> str:
    if date_only:
        return dt.strftime("%Y-%m-%d")
    text = dt.isoformat(timespec="seconds")
    if text.endswith("+00:00"):
        text = text[:-6] + "Z"
    return text


def normalize_published_at(value: Any) -> str | None:
    """把常见发布时间格式归一化为 ISO 8601；无法解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 10_000_000_000:
            ts /= 1000.0
        try:
            return _format_datetime(datetime.fromtimestamp(ts, tz=timezone.utc))
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip().strip("\"'")
    if not text or len(text) > 120:
        return None
    # 纯数字时间戳（秒或毫秒）
    if re.fullmatch(r"\d{10,13}", text):
        return normalize_published_at(int(text))
    # 中文日期：2024年1月2日 / 2024年1月2日 10:30(:00)
    match = _CHINESE_DATE_RE.match(text)
    if match:
        year, month, day, hour, minute, second = match.groups()
        try:
            dt = datetime(
                int(year),
                int(month),
                int(day),
                int(hour or 0),
                int(minute or 0),
                int(second or 0),
            )
        except ValueError:
            return None
        return _format_datetime(dt, date_only=hour is None)
    date_only = bool(_DATE_ONLY_RE.match(text))
    # 兼容 +0800 / 空白分隔的时区写法
    candidate = text.replace("Z", "+00:00")
    candidate = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", candidate)
    candidate = re.sub(r"\s+([+-]\d{2}:\d{2})$", r"\1", candidate)
    try:
        dt = datetime.fromisoformat(candidate)
        return _format_datetime(dt, date_only=date_only)
    except ValueError:
        pass
    # RFC 2822，如 Tue, 02 Jan 2024 03:04:05 GMT
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            return _format_datetime(dt, date_only=date_only)
    except (TypeError, ValueError, OverflowError):
        pass
    # 常见非 ISO 格式
    formats = (
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%Y.%m.%d %H:%M:%S",
        "%Y.%m.%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y%m%d",
    )
    for fmt in formats:
        try:
            dt = datetime.strptime(text, fmt)
            return _format_datetime(dt, date_only=date_only)
        except ValueError:
            continue
    return None


def _walk_json(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _from_json_ld(soup: Any) -> tuple[str, str] | None:
    nodes: list[dict[str, Any]] = []
    for script in soup.find_all("script"):
        script_type = str(script.get("type") or "").lower()
        if "ld+json" not in script_type:
            continue
        raw = script.string if script.string is not None else script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        nodes.extend(_walk_json(payload))
    # 按 _JSON_KEYS 的优先级取值，避免 dateCreated 出现在 datePublished 之前时误取创建时间
    for wanted in _JSON_KEYS:
        for node in nodes:
            for key, value in node.items():
                if key.lower() == wanted and isinstance(value, str):
                    normalized = normalize_published_at(value)
                    if normalized:
                        return normalized, "jsonld:" + key
    return None


def _from_meta(soup: Any) -> tuple[str, str] | None:
    found: dict[str, str] = {}
    for tag in soup.find_all("meta"):
        key = tag.get("property") or tag.get("name") or tag.get("itemprop") or tag.get("http-equiv")
        content = tag.get("content")
        if isinstance(key, str) and isinstance(content, str):
            found.setdefault(key.strip().lower(), content)
    for key in _META_KEYS:
        value = found.get(key)
        if value:
            normalized = normalize_published_at(value)
            if normalized:
                return normalized, "meta:" + key
    return None


def _from_time(soup: Any) -> tuple[str, str] | None:
    preferred = []
    fallback = []
    for tag in soup.find_all("time"):
        raw = tag.get("datetime") or tag.get_text(" ", strip=True)
        if not raw:
            continue
        marker = " ".join(
            [
                str(tag.get("itemprop") or ""),
                str(tag.get("id") or ""),
                " ".join(str(item) for item in (tag.get("class") or [])),
            ]
        ).lower()
        if any(token in marker for token in ("publish", "pubdate", "date")):
            preferred.append(raw)
        else:
            fallback.append(raw)
    for raw in preferred + fallback:
        normalized = normalize_published_at(raw)
        if normalized:
            return normalized, "time"
    return None


def extract_page_metadata(html: str, url: str = "") -> dict[str, str]:
    """从 HTML 中提取页面声明的发布时间。

    返回值只包含识别到的字段：
      - published_at: ISO 8601 字符串
      - published_at_source: jsonld:<key> / meta:<key> / time
    没有可靠发布时间时返回空 dict。
    """
    if not isinstance(html, str) or not html.strip():
        return {}
    sample = html[:_MAX_HTML_CHARS]
    lower = sample.lower()
    if "<meta" not in lower and "ld+json" not in lower and "<time" not in lower:
        return {}
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(sample, "html.parser")
    except Exception:
        return {}
    for extractor in (_from_meta, _from_json_ld, _from_time):
        try:
            found = extractor(soup)
        except Exception:
            found = None
        if found:
            published_at, source = found
            result = {"published_at": published_at, "published_at_source": source}
            if url:
                result["published_from_url"] = url
            return result
    return {}
