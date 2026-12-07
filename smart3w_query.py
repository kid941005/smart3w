"""搜索查询解析与结果过滤。

把 DeepSeek/SearXNG 风格的查询操作符解析成统一结构，供不同 provider
和本地过滤复用。这里不做网络请求，也不依赖 provider 模块。
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone


@dataclass
class ParsedQuery:
    """解析后的查询；raw 保留用户原始输入，cleaned 用于不支持操作符的 provider。"""

    raw: str
    cleaned: str
    sites: list[str] = field(default_factory=list)
    exclude_sites: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)
    exclude_phrases: list[str] = field(default_factory=list)
    exclude_terms: list[str] = field(default_factory=list)
    language: str = ""
    after: datetime | None = None
    before: datetime | None = None

    @property
    def has_filters(self) -> bool:
        return bool(
            self.sites
            or self.exclude_sites
            or self.phrases
            or self.exclude_phrases
            or self.exclude_terms
            or self.after
            or self.before
        )


_TOKEN_RE = re.compile(r'(?P<neg>-)?(?:"(?P<phrase>[^"]*)"|(?P<bare>[^\s"]+))')
_DATE_RE = re.compile(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$")


def _normalize_host(value: str) -> str:
    value = value.strip().lower()
    if "://" in value:
        try:
            value = urllib.parse.urlsplit(value).hostname or value
        except ValueError:
            return ""
    value = value.split("/", 1)[0]
    return value.strip(".")


def _parse_date(value: str, *, end: bool) -> datetime | None:
    match = _DATE_RE.match(value.strip())
    if not match:
        return None
    year = int(match.group(1))
    month = int(match.group(2) or (12 if end else 1))
    day = int(match.group(3) or (31 if end and not match.group(2) else 1))
    try:
        if end:
            # before:2025 表示 2025-12-31 结束；before:2025-06 表示 6 月最后一天。
            if match.group(3):
                return datetime(year, month, day, 23, 59, 59, tzinfo=timezone.utc)
            if match.group(2):
                if month == 12:
                    return datetime(year, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
                return datetime(year, month + 1, 1, tzinfo=timezone.utc) - timedelta(seconds=1)
            return datetime(year, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
        return datetime(year, month, day, tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_query(query: str) -> ParsedQuery:
    """解析 site:/lang:/after:/before:/短语/排除词；无法识别的 token 原样保留。"""
    raw = query if isinstance(query, str) else ""
    raw = raw.strip()
    cleaned_parts: list[str] = []
    parsed = ParsedQuery(raw=raw, cleaned="")

    for match in _TOKEN_RE.finditer(raw):
        negated = bool(match.group("neg"))
        phrase = match.group("phrase")
        bare = match.group("bare")
        token = phrase if phrase is not None else (bare or "")
        token = token.strip()
        if not token:
            continue

        lower = token.lower()
        if lower.startswith("site:"):
            host = _normalize_host(token[5:])
            if host:
                (parsed.exclude_sites if negated else parsed.sites).append(host)
            continue
        if lower.startswith("lang:") and not negated:
            value = token[5:].strip()
            if value:
                parsed.language = value
            continue
        if lower.startswith("after:") and not negated:
            value = _parse_date(token[6:], end=False)
            if value is not None:
                parsed.after = value
            continue
        if lower.startswith("before:") and not negated:
            value = _parse_date(token[7:], end=True)
            if value is not None:
                parsed.before = value
            continue

        if phrase is not None:
            if negated:
                parsed.exclude_phrases.append(phrase)
            else:
                parsed.phrases.append(phrase)
                cleaned_parts.append(f'"{phrase}"')
            continue
        if negated:
            parsed.exclude_terms.append(token)
        else:
            cleaned_parts.append(token)

    parsed.cleaned = " ".join(cleaned_parts).strip()
    # 去重但保持首次出现顺序
    for name in ("sites", "exclude_sites", "phrases", "exclude_phrases", "exclude_terms"):
        values = getattr(parsed, name)
        setattr(parsed, name, list(dict.fromkeys(values)))
    return parsed


def _host_matches(host: str, site: str) -> bool:
    host = host.lower().strip(".")
    site = site.lower().strip(".")
    return host == site or host.endswith("." + site)


def _result_host(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower().strip(".")
    except ValueError:
        return ""


def _published_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def matches_result(parsed: ParsedQuery, result: dict) -> bool:
    """按解析出的 site/短语/排除词/日期过滤单条结果。

    显式日期过滤时，没有发布时间的条目会被丢弃；没有日期过滤时保留未知日期。
    """
    if not isinstance(result, dict):
        return False
    url = result.get("url")
    if not isinstance(url, str):
        return False
    host = _result_host(url)
    if parsed.sites and not any(_host_matches(host, site) for site in parsed.sites):
        return False
    if parsed.exclude_sites and any(_host_matches(host, site) for site in parsed.exclude_sites):
        return False

    haystack = " ".join(
        str(result.get(key) or "")
        for key in ("title", "snippet", "summary", "content")
    ).casefold()
    if parsed.phrases and not all(p.casefold() in haystack for p in parsed.phrases):
        return False
    if parsed.exclude_phrases and any(p.casefold() in haystack for p in parsed.exclude_phrases):
        return False
    if parsed.exclude_terms and any(term.casefold() in haystack for term in parsed.exclude_terms):
        return False

    if parsed.after or parsed.before:
        published = _published_datetime(result.get("published_at"))
        if published is None:
            return False
        if parsed.after and published < parsed.after:
            return False
        if parsed.before and published > parsed.before:
            return False
    return True
