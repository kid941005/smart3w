"""网页不可信内容边界包装工具。

在工具输出边界用显式标签包住外部网页内容，并中和正文内伪造的同名边界标签，
降低网页提示注入借假边界逃逸的风险。它只是提示注入缓解措施，不是安全边界：
模型仍可能忽略标记，调用方不得把它当作访问控制、沙箱或可信内容来源证明。
只处理边界标签，不整体转义正文，因此正常 HTML、Markdown 和代码保持原样。
"""

from __future__ import annotations

import copy
import html
import unicodedata
from typing import Any

__all__ = ["wrap_untrusted", "wrap_result_content", "wrap_results"]

_OPEN_TAG = "<untrusted-web-content"
_CLOSE_TAG = "</untrusted-web-content>"
_SOURCE_MAX_CHARS = 500
_MARKER_MAX_CHARS = 64
_NAME_PARTS = ("untrusted", "web", "content")
_SEPARATOR_CHARS = "-_"
_DEFAULT_FIELDS = ("content", "snippet", "summary")
_DEFAULT_SOURCE_KEYS = ("url",)


def _clean_attr(value: str, max_chars: int) -> str:
    """Remove control/format characters, trim, and cap an attribute value."""
    cleaned = "".join(char for char in value if not unicodedata.category(char).startswith("C"))
    return cleaned.strip()[:max_chars].strip()


def _boundary_name_end(text: str, start: int) -> int | None:
    """Return the end of a boundary-like tag name at start, or None."""
    pos = start
    length = len(text)
    for index, part in enumerate(_NAME_PARTS):
        if index:
            sep_start = pos
            while pos < length and (text[pos] in _SEPARATOR_CHARS or text[pos].isspace()):
                pos += 1
            if pos == sep_start:
                return None
        if pos + len(part) > length or text[pos : pos + len(part)].lower() != part:
            return None
        pos += len(part)
    return pos


def _boundary_tag_end(text: str, start: int) -> int | None:
    """Return the end of a boundary tag beginning at "<", else None.

    Handles mixed case, hyphen/underscore/whitespace name separators, arbitrary
    attributes (including > inside quoted values), self-closing and closing tags.
    For an unterminated opening prefix, returns only the tag-name end so callers
    can neutralize the "<" without discarding the rest of the document.
    """
    length = len(text)
    pos = start + 1
    while pos < length and text[pos].isspace():
        pos += 1
    if pos < length and text[pos] == "/":
        pos += 1
    while pos < length and text[pos].isspace():
        pos += 1
    name_end = _boundary_name_end(text, pos)
    if name_end is None:
        return None
    if name_end < length and not (text[name_end].isspace() or text[name_end] in "/>"):
        return None

    pos = name_end
    quote = ""
    while pos < length:
        char = text[pos]
        if quote:
            if char == quote:
                quote = ""
        elif char == '"' or char == "'":
            quote = char
        elif char == ">":
            return pos + 1
        pos += 1
    return name_end


def _neutralize_boundary_tags(text: str) -> str:
    """HTML-escape only the angle brackets of untrusted boundary tag spans."""
    if "<" not in text:
        return text
    parts: list[str] = []
    cursor = 0
    length = len(text)
    while cursor < length:
        start = text.find("<", cursor)
        if start < 0:
            parts.append(text[cursor:])
            break
        end = _boundary_tag_end(text, start)
        if end is None:
            parts.append(text[cursor : start + 1])
            cursor = start + 1
            continue
        parts.append(text[cursor:start])
        parts.append(text[start:end].replace("<", "&lt;").replace(">", "&gt;"))
        cursor = end
    return "".join(parts)


def _opening_tag(source: str, marker_id: str) -> str:
    attrs: list[str] = []
    if source:
        attrs.append(f'source="{html.escape(source, quote=True)}"')
    if marker_id:
        attrs.append(f'id="{html.escape(marker_id, quote=True)}"')
    if not attrs:
        return f"{_OPEN_TAG}>"
    return f"{_OPEN_TAG} {' '.join(attrs)}>"


def wrap_untrusted(content: str, *, source: str = "", marker_id: str = "") -> str:
    """Wrap untrusted web content in exactly one boundary element.

    Args:
        content: Untrusted text. Must be a str; empty content returns ``""``.
        source: Optional URL or short label, capped at 500 chars after removing
            control/format characters. Escaped as a double-quoted attribute.
        marker_id: Optional id, capped at 64 chars after removing control/format
            characters. Escaped as a double-quoted attribute.

    Existing boundary tags inside ``content`` (case-insensitive, including
    closing, self-closing, attribute-bearing, quoted and underscore variants)
    have their angle brackets replaced with HTML entities. Other HTML and text
    are preserved. Passing an already clean wrapper generated with the same
    ``source`` and ``marker_id`` is a no-op; otherwise old tags are neutralized
    and the result is wrapped once, never nested. This mitigates prompt
    injection only and is not a security boundary.
    """
    if not isinstance(content, str):
        raise TypeError("content must be a str")
    if not isinstance(source, str):
        raise TypeError("source must be a str")
    if not isinstance(marker_id, str):
        raise TypeError("marker_id must be a str")
    if not content:
        return ""

    clean_source = _clean_attr(source, _SOURCE_MAX_CHARS)
    clean_marker = _clean_attr(marker_id, _MARKER_MAX_CHARS)
    opening = _opening_tag(clean_source, clean_marker)
    if content.startswith(opening) and content.endswith(_CLOSE_TAG):
        body_end = len(content) - len(_CLOSE_TAG)
        if body_end >= len(opening):
            body = content[len(opening) : body_end]
            if _neutralize_boundary_tags(body) == body:
                return content

    cleaned = _neutralize_boundary_tags(content)
    return f"{opening}{cleaned}{_CLOSE_TAG}"


def _source_from_result(result: dict[str, Any], source_keys: tuple[str, ...]) -> str:
    for key in source_keys:
        value = result.get(key)
        if isinstance(value, str):
            cleaned = _clean_attr(value, _SOURCE_MAX_CHARS)
            if cleaned:
                return cleaned
    return ""


def wrap_result_content(
    result: dict[str, Any],
    *,
    fields: tuple[str, ...] = _DEFAULT_FIELDS,
    source_keys: tuple[str, ...] = _DEFAULT_SOURCE_KEYS,
    marker_id: str = "",
) -> dict[str, Any]:
    """Deep-copy a result and wrap its non-empty string fields in place.

    Only top-level fields named in ``fields`` are touched; other strings,
    non-string values and all metadata are left unchanged. ``source`` is the
    first usable string from ``source_keys`` (for example ``("url",)`` or
    ``("effective_url", "url")``). The same ``marker_id`` is used on every
    wrapped field. Inputs are never mutated. Already clean wrappers for the
    same source/marker are left unchanged; a stale wrapper with different
    metadata is neutralized and replaced once. Not a security boundary.
    """
    if not isinstance(result, dict):
        raise TypeError("result must be a dict")
    if not isinstance(marker_id, str):
        raise TypeError("marker_id must be a str")
    copied: dict[str, Any] = copy.deepcopy(result)
    source = _source_from_result(copied, source_keys)
    for field in fields:
        value = copied.get(field)
        if isinstance(value, str) and value:
            copied[field] = wrap_untrusted(value, source=source, marker_id=marker_id)
    return copied


def wrap_results(
    results: list[dict[str, Any]],
    *,
    fields: tuple[str, ...] = _DEFAULT_FIELDS,
    source_keys: tuple[str, ...] = _DEFAULT_SOURCE_KEYS,
    marker_id: str = "",
) -> list[dict[str, Any]]:
    """Deep-copy a top-level list of result dicts and wrap each matching field.

    Each dict is passed through :func:`wrap_result_content`; nested dicts or
    lists are copied but not recursively wrapped. The list and original dicts
    are never mutated. The same ``marker_id`` is reused for every result/field.
    Boundary markers mitigate prompt injection only, not a security boundary.
    """
    if not isinstance(results, list):
        raise TypeError("results must be a list")
    return [wrap_result_content(item, fields=fields, source_keys=source_keys, marker_id=marker_id) for item in results]
