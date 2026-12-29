"""确定性证据审计：零 LLM、纯 Python 标准库的引文/数字/引用核验。

本模块只做确定性的“是否出现”检查，不联网、不调用模型、不做语义蕴含判断。

证据 ID 约定
------------
* 报告中的证据引用写作方括号形式：``[E1]``、``[E12]``，或逗号/分号/空白分隔的
  ``[E1, E2]``。``E<数字>`` 大小写不敏感，``E01`` 与 ``E1`` 归一为 ``E1``。
* ``sources`` 中每项可用 ``id`` 或 ``evidence_id`` 声明证据 ID；声明过的任意 ID
  也可在报告里以 ``[<id>]`` 形式引用（大小写不敏感，输出保留声明时的写法）。
* ``evidence_ids`` 参数可额外补充已知 ID（字符串、字符串可迭代对象或映射的键）；
  这些 ID 若没有绑定到具体 source，只能被识别、不能用于核验。
* 不在已知集合里的 ``[E<数字>]`` 进入 ``unknownEvidenceIds``；引用未知 ID 的断言
  会被标记为 ``flagged``（reason=``unknown_evidence_id``）。

URL 约定
--------
* 从报告提取 HTTP(S) URL（Markdown 内联/引用式链接、图片链接、引用定义、裸 URL、
  尖括号 autolink），复用 ``smart3w_url_utils.normalize_url`` 归一化（小写
  scheme/host、去默认端口、去 fragment、去追踪参数、排序 query、去 userinfo）
  后去重匹配。引用定义中的 URL 本身也计入审计，不能借定义行隐藏未知链接。
* 不在来源集合中的 URL 进入 ``unknownUrls``；回答引用到的来源正文为空或
  ``fetched=False`` 时进入 ``unfetchedUrls``。

断言与核验规则
--------------
* 审计两类断言：引号断言（ASCII 双引号、弯双引号“”、直角引号「」『』、弯单引号‘’）
  与数字断言（整数、小数、千分位、百分比、可选负号）。数字在报告中以完整 token
  提取并排除引号内、URL 内、代码块/行内代码内、证据 ID 与方括号脚注内的内容。
* 引号断言：仅做空白折叠 + ``casefold`` 的保守归一后，判断是否为被引来源正文的
  子串。数字断言：按同一数字 token 规则从来源正文提取 token 集合，要求原始语义
  精确一致（``1`` 不命中 ``12``/``1.5``/``1,000``/``1%``，``50%`` 不命中 ``50``）。
* 引用作用域是句子/分句（按换行、中文 ``。！？；``、``|`` 切分；ASCII ``!?;.``
  仅在行尾或后接空白时切分，避免截断 URL 查询串；引号内不切）。
  同一句子/分句内的全部证据 ID 与 URL 引用作用于其中每条断言；引用多个来源时
  采用“全部通过”规则：所有被引来源都已抓取且都包含该断言才算 ``verified``，
  部分命中标记 ``flagged``（reason=``partial_match``），全部未命中为 ``not_found``。
* 没有任何引用（既无已知/未知证据 ID，也无 URL）的引号/数字断言标记 ``flagged``
  （reason=``uncited_claim``），绝不默认通过。
* 状态优先级：``unknown_evidence_id`` > ``unknown_url`` > ``unfetched_source`` >
  ``uncited_claim`` > ``unresolved_evidence`` > 命中结果（``matched`` /
  ``partial_match`` / ``not_found``）。
* 仅出现未知证据 ID 而没有引号/数字断言的句子会生成一条 ``kind=evidence_ref`` 的
  ``flagged`` 记录，避免未知引用从 claims 明细中消失。

汇总口径
--------
* ``passRate = verified / (verified + flagged)``；没有任何断言时按 fail-closed
  定义为 ``0.0``。
* ``success`` 为真当且仅当至少有一条 ``verified`` 断言、零条 ``flagged`` 断言，
  且 ``unknownUrls``、``unfetchedUrls``、``unknownEvidenceIds`` 均为空。
* ``urlsChecked`` 是报告中去重后的归一化 URL 数量（含未知 URL）。
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from smart3w_url_utils import normalize_url

__all__ = ["audit_report"]

_HTTP_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.IGNORECASE)
_BRACKET_GROUP_RE = re.compile(r"\[([^\[\]\n]+)\]")
_EVIDENCE_TOKEN_RE = re.compile(r"^E(\d+)$", re.IGNORECASE)
_ID_SPLIT_RE = re.compile(r"[,;，；、\s]+")
_NUMBER_TOKEN = r"-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?%)?"
_NUMBER_RE = re.compile(rf"(?<![0-9A-Za-z_.,])(?P<token>{_NUMBER_TOKEN})(?![0-9A-Za-z_])(?![.,]\d)")
_QUOTE_RE = re.compile('"([^"\n]+)"|“([^”\n]+)”|「([^」\n]+)」|『([^』\n]+)』|‘([^’\n]+)’')
_INLINE_CODE_RE = re.compile(r"`+[^`\n]*`+")
_LINK_TARGET_RE = re.compile(r"!?\[([^\]\n]*)\]\([^)\n]*\)")
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
_REF_DEF_RE = re.compile(r"^\s{0,3}\[([^\]\n]+)\]:\s*(?:<([^>\n]+)>|(\S+))")
_FULL_REF_LINK_RE = re.compile(r"(!?)\[([^\]\n]+)\]\[([^\]\n]*)\]")
_SHORTCUT_REF_LINK_RE = re.compile(r"(!?)\[([^\]\n]+)\](?!\s*[:(\[])")
_LINE_PREFIX_RE = re.compile(r"^\s*(?:>\s*)*(?:#{1,6}\s+|[-*+]\s+|\d{1,3}[.)]\s+)?")
_QUOTE_OPEN_TO_CLOSE = {'"': '"', "“": "”", "「": "」", "『": "』", "‘": "’"}
_TRAILING_URL_PUNCT = ".,;:!?'\"*_~"
_BRACKET_PAIRS = {")": "(", "]": "[", "}": "{"}


@dataclass(slots=True)
class _Source:
    index: int
    url: str
    normalized_url: str
    evidence_id: str | None
    content: str
    fetched: bool
    _norm_content: str | None = None
    _numbers: frozenset[str] | None = None


def _canonical_evidence_id(raw: object) -> str:
    value = str(raw).strip().strip("[]").strip()
    match = _EVIDENCE_TOKEN_RE.match(value)
    if match:
        return f"E{int(match.group(1))}"
    return value


def _coerce_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off", ""}
    return bool(value)


def _source_content(source: Mapping[str, Any]) -> str:
    fallback: str | None = None
    for key in ("content", "text", "body"):
        value = source.get(key)
        if value is None:
            continue
        text = value if isinstance(value, str) else str(value)
        if text.strip():
            return text
        if fallback is None:
            fallback = text
    return fallback or ""


def _trim_url(raw: str) -> str:
    value = raw
    changed = True
    while value and changed:
        changed = False
        while value and value[-1] in _TRAILING_URL_PUNCT:
            value = value[:-1]
            changed = True
        while value and value[-1] in _BRACKET_PAIRS:
            close = value[-1]
            if value.count(close) > value.count(_BRACKET_PAIRS[close]):
                value = value[:-1]
                changed = True
            else:
                break
    return value


def _normalize_http_url(raw: str) -> str | None:
    value = (raw or "").strip()
    if not value:
        return None
    try:
        parsed = urllib.parse.urlsplit(value)
        host = parsed.hostname
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not host:
        return None
    normalized = normalize_url(value)
    if not normalized:
        return None
    try:
        final = urllib.parse.urlsplit(normalized)
        if not final.hostname:
            return None
    except ValueError:
        return None
    return normalized


def _find_urls(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for match in _HTTP_URL_RE.finditer(text):
        normalized = _normalize_http_url(_trim_url(match.group(0)))
        if normalized:
            found.append((match.start(), normalized))
    return found


def _find_evidence_ids(text: str, known_ids: Mapping[str, str]) -> list[tuple[int, str, bool]]:
    """返回 (位置, 规范 ID, 是否已知) 列表；未知的仅识别 E<数字> 形态。"""
    found: list[tuple[int, str, bool]] = []
    for match in _BRACKET_GROUP_RE.finditer(text):
        inner = match.group(1)
        for token in _ID_SPLIT_RE.split(inner):
            token = token.strip()
            if not token:
                continue
            evidence_match = _EVIDENCE_TOKEN_RE.match(token)
            if evidence_match:
                canonical = f"E{int(evidence_match.group(1))}"
                known = known_ids.get(canonical.casefold())
                found.append((match.start(), known or canonical, known is not None))
            else:
                known = known_ids.get(token.casefold())
                if known is not None:
                    found.append((match.start(), known, True))
    return found


def _strip_evidence_brackets(text: str, known_ids: Mapping[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        inner = match.group(1)
        tokens = [token for token in _ID_SPLIT_RE.split(inner) if token]
        if not tokens:
            return match.group(0)
        followed_by_paren = match.end() < len(text) and text[match.end()] == "("
        for token in tokens:
            token = token.strip()
            if _EVIDENCE_TOKEN_RE.match(token) or token.casefold() in known_ids:
                return " "
            if token.isdigit() and not followed_by_paren:
                return " "
        return match.group(0)

    return _BRACKET_GROUP_RE.sub(replace, text)


def _visible_text(unit: str, known_ids: Mapping[str, str]) -> str:
    text = _strip_evidence_brackets(unit, known_ids)
    text = _LINK_TARGET_RE.sub(lambda match: match.group(1), text)
    text = _HTTP_URL_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    return text


def _extract_assertions(visible: str) -> list[tuple[int, str, str]]:
    quotes: list[tuple[int, int, str]] = []
    assertions: list[tuple[int, str, str]] = []
    for match in _QUOTE_RE.finditer(visible):
        inner = next((group for group in match.groups() if group is not None), "").strip()
        if not inner:
            continue
        quotes.append((match.start(), match.end(), inner))
        assertions.append((match.start(), "quote", inner))
    for match in _NUMBER_RE.finditer(visible):
        start, end = match.span()
        if any(q_start <= start and end <= q_end for q_start, q_end, _ in quotes):
            continue
        assertions.append((start, "number", match.group("token")))
    assertions.sort(key=lambda item: (item[0], 0 if item[1] == "quote" else 1))
    return assertions


def _strip_fenced_code(text: str) -> str:
    kept: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        stripped = line.lstrip()
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence = stripped[:3]
            continue
        kept.append(line)
    return "\n".join(kept)


def _split_units(line: str) -> list[str]:
    units: list[str] = []
    buffer: list[str] = []
    closer: str | None = None
    for index, char in enumerate(line):
        buffer.append(char)
        if closer is not None:
            if char == closer:
                closer = None
            continue
        if char in _QUOTE_OPEN_TO_CLOSE:
            closer = _QUOTE_OPEN_TO_CLOSE[char]
            continue
        next_char = line[index + 1] if index + 1 < len(line) else ""
        # CJK terminators always split. ASCII sentence punctuation only splits
        # at end of line or before whitespace so URL queries like ?a=1 are kept.
        if char in "。！？；|":
            units.append("".join(buffer))
            buffer = []
            continue
        if char in "!?;.":
            if not next_char or next_char.isspace():
                units.append("".join(buffer))
                buffer = []
    if buffer:
        units.append("".join(buffer))
    return [unit for unit in (item.strip() for item in units) if unit]


def _ref_label(label: str) -> str:
    return " ".join(label.split()).casefold()


def _reference_definitions(report: str) -> dict[str, str]:
    """收集引用式链接定义：规范化 label -> 目标 URL（首次定义生效）。"""
    definitions: dict[str, str] = {}
    for raw_line in _strip_fenced_code(report).splitlines():
        match = _REF_DEF_RE.match(raw_line)
        if match is None:
            continue
        label = _ref_label(match.group(1))
        destination = _trim_url((match.group(2) or match.group(3) or "").strip())
        if label and destination and label not in definitions:
            definitions[label] = destination
    return definitions


def _resolve_reference_links(line: str, definitions: dict[str, str]) -> str:
    """把引用式链接展开成内联链接，让断言按位置归属到对应来源 URL。"""
    if not definitions:
        return line

    def replace_full(match: re.Match[str]) -> str:
        bang, text, label = match.groups()
        key = _ref_label(label or text)
        destination = definitions.get(key)
        if destination is None:
            return match.group(0)
        # [E1][E2] 这类证据 ID 连写保持原语义，由证据 ID 绑定决定来源。
        if label and _EVIDENCE_TOKEN_RE.match(label.strip()):
            return match.group(0)
        return f"{bang}[{text}]({destination})"

    def replace_shortcut(match: re.Match[str]) -> str:
        bang, label = match.groups()
        destination = definitions.get(_ref_label(label))
        if destination is None:
            return match.group(0)
        return f"{bang}[{label}]({destination})"

    line = _FULL_REF_LINK_RE.sub(replace_full, line)
    return _SHORTCUT_REF_LINK_RE.sub(replace_shortcut, line)


def _iter_units(report: str) -> list[str]:
    units: list[str] = []
    definitions = _reference_definitions(report)
    for raw_line in _strip_fenced_code(report).splitlines():
        definition = _REF_DEF_RE.match(raw_line)
        if definition is not None:
            destination = _trim_url((definition.group(2) or definition.group(3) or "").strip())
            # 引用定义行不产生断言，但其中的 HTTP(S) URL 必须进入 URL 审计。
            if _normalize_http_url(destination):
                units.append(destination)
            continue
        line = _INLINE_CODE_RE.sub(" ", raw_line)
        line = _LINE_PREFIX_RE.sub("", line)
        line = _resolve_reference_links(line, definitions)
        units.extend(_split_units(line))
    return units


def _normalize_quote(text: str) -> str:
    return " ".join(text.split()).casefold()


def _canonical_number(token: str) -> str:
    return re.sub(r"\s+%", "%", token)


def _source_numbers(source: _Source) -> frozenset[str]:
    if source._numbers is None:
        source._numbers = frozenset(
            _canonical_number(match.group("token")) for match in _NUMBER_RE.finditer(source.content)
        )
    return source._numbers


def _check_source(source: _Source, kind: str, text: str) -> bool | None:
    if not source.fetched:
        return None
    if kind == "quote":
        if source._norm_content is None:
            source._norm_content = _normalize_quote(source.content)
        return _normalize_quote(text) in source._norm_content
    return _canonical_number(text) in _source_numbers(source)


def _excerpt(unit: str, limit: int = 500) -> str:
    collapsed = " ".join(unit.split())
    if len(collapsed) > limit:
        return collapsed[: limit - 1].rstrip() + "…"
    return collapsed


def _source_display_url(source: _Source) -> str:
    if source.normalized_url:
        return source.normalized_url
    if source.evidence_id:
        return source.evidence_id
    return f"source[{source.index}]"


def _append_unique(target: list[str], seen: set[str], value: str) -> None:
    if value and value not in seen:
        seen.add(value)
        target.append(value)


def audit_report(
    report_markdown: str,
    sources: list[dict[str, Any]],
    *,
    evidence_ids: Iterable[str] | Mapping[str, object] | None = None,
) -> dict[str, Any]:
    """确定性审计 Markdown 报告中的 URL 引用、证据 ID、引号断言与数字断言。

    参数：
        report_markdown: 待审计的 Markdown 文本。
        sources: 来源列表；每项支持 ``url``、``id``/``evidence_id``、
            ``content``/``text``/``body``、``fetched``、``title``。正文为空或
            ``fetched=False`` 视为未成功抓取。
        evidence_ids: 可选的额外已知证据 ID 集合（字符串、可迭代字符串或映射的键）。

    返回：
        可直接 JSON 序列化的字典，包含 ``success``、``passRate``、
        ``verifiedClaims``、``flaggedClaims``、``totalClaims``、``unknownUrls``、
        ``unfetchedUrls``、``unknownEvidenceIds``、``claims``、``sourceCount``、
        ``urlsChecked``。每条 claim 含 ``index``、``kind``、``status``、``reason``、
        ``text``、``excerpt``、``evidence_ids``、``unknown_evidence_ids``、
        ``unresolved_evidence_ids``、``urls``、``unknown_urls``、``source_indices``、
        ``source_checks``，便于机器复验。
    """
    report = report_markdown if isinstance(report_markdown, str) else ""
    source_list: list[Any] = list(sources) if isinstance(sources, list) else []

    known_ids: dict[str, str] = {}
    id_to_index: dict[str, int] = {}
    source_url_map: dict[str, int] = {}
    by_index: dict[int, _Source] = {}
    source_objs: list[_Source] = []

    for index, raw_source in enumerate(source_list):
        if not isinstance(raw_source, Mapping):
            continue
        raw_url = str(raw_source.get("url") or "").strip()
        normalized_url = _normalize_http_url(raw_url) or ""
        raw_id: object = raw_source.get("id")
        if raw_id is None:
            raw_id = raw_source.get("evidence_id")
        evidence_id: str | None = None
        if raw_id is not None and str(raw_id).strip():
            evidence_id = _canonical_evidence_id(raw_id) or None
        content = _source_content(raw_source)
        fetched_raw = raw_source.get("fetched", True)
        fetched = True if fetched_raw is None else _coerce_bool(fetched_raw)
        fetched = fetched and bool(content.strip())
        source = _Source(
            index=index,
            url=raw_url,
            normalized_url=normalized_url,
            evidence_id=evidence_id,
            content=content,
            fetched=fetched,
        )
        source_objs.append(source)
        by_index[index] = source
        if normalized_url and normalized_url not in source_url_map:
            source_url_map[normalized_url] = index
        if evidence_id:
            key = evidence_id.casefold()
            if key not in known_ids:
                known_ids[key] = evidence_id
                id_to_index[evidence_id] = index

    extra_ids: list[str] = []
    if evidence_ids is not None:
        if isinstance(evidence_ids, Mapping):
            extra_ids = [str(key) for key in evidence_ids.keys()]
        elif isinstance(evidence_ids, str):
            extra_ids = [evidence_ids]
        else:
            extra_ids = [str(item) for item in evidence_ids]
    for raw_id in extra_ids:
        canonical = _canonical_evidence_id(raw_id)
        if canonical:
            known_ids.setdefault(canonical.casefold(), canonical)

    claims: list[dict[str, Any]] = []
    unknown_urls: list[str] = []
    unknown_urls_seen: set[str] = set()
    unfetched_urls: list[str] = []
    unfetched_urls_seen: set[str] = set()
    unknown_evidence_ids: list[str] = []
    unknown_evidence_seen: set[str] = set()
    report_urls_seen: set[str] = set()

    for unit in _iter_units(report):
        url_hits = _find_urls(unit)
        id_hits = _find_evidence_ids(unit, known_ids)
        visible = _visible_text(unit, known_ids)
        assertions = _extract_assertions(visible)

        unit_evidence_ids: list[str] = []
        unit_evidence_seen: set[str] = set()
        unit_unknown_ids: list[str] = []
        unit_unknown_seen: set[str] = set()
        unit_known_ids: list[str] = []
        unit_known_seen: set[str] = set()
        for _, canonical, known in id_hits:
            _append_unique(unit_evidence_ids, unit_evidence_seen, canonical)
            if known:
                _append_unique(unit_known_ids, unit_known_seen, canonical)
            else:
                _append_unique(unit_unknown_ids, unit_unknown_seen, canonical)
                _append_unique(unknown_evidence_ids, unknown_evidence_seen, canonical)

        unit_urls: list[str] = []
        unit_urls_seen: set[str] = set()
        unit_unknown_urls: list[str] = []
        unit_unknown_urls_seen: set[str] = set()
        for _, normalized in url_hits:
            report_urls_seen.add(normalized)
            _append_unique(unit_urls, unit_urls_seen, normalized)
            if normalized not in source_url_map:
                _append_unique(unit_unknown_urls, unit_unknown_urls_seen, normalized)
                _append_unique(unknown_urls, unknown_urls_seen, normalized)
            else:
                matched_source = by_index.get(source_url_map[normalized])
                if matched_source is not None and not matched_source.fetched:
                    _append_unique(unfetched_urls, unfetched_urls_seen, _source_display_url(matched_source))

        for canonical in unit_known_ids:
            source_index = id_to_index.get(canonical)
            if source_index is not None:
                matched_source = by_index.get(source_index)
                if matched_source is not None and not matched_source.fetched:
                    _append_unique(unfetched_urls, unfetched_urls_seen, _source_display_url(matched_source))

        resolved_positions: list[tuple[int, int]] = []
        for position, canonical, known in id_hits:
            if not known:
                continue
            source_index = id_to_index.get(canonical)
            if source_index is not None:
                resolved_positions.append((position, source_index))
        for position, normalized in url_hits:
            source_index = source_url_map.get(normalized)
            if source_index is not None:
                resolved_positions.append((position, source_index))
        resolved_positions.sort(key=lambda item: item[0])
        source_indices: list[int] = []
        for _, source_index in resolved_positions:
            if source_index not in source_indices:
                source_indices.append(source_index)

        unresolved_ids = [cid for cid in unit_known_ids if cid not in id_to_index]

        def build_source_checks(kind: str, text: str) -> list[dict[str, Any]]:
            checks: list[dict[str, Any]] = []
            for source_index in source_indices:
                source = by_index.get(source_index)
                if source is None:
                    continue
                found: bool | None = None
                if kind in ("quote", "number") and source.fetched:
                    found = _check_source(source, kind, text)
                checks.append(
                    {
                        "source_index": source.index,
                        "evidence_id": source.evidence_id,
                        "url": source.normalized_url or source.url,
                        "fetched": source.fetched,
                        "found": found,
                    }
                )
            return checks

        def make_claim(
            kind: str,
            status: str,
            reason: str,
            text: str,
            source_checks: list[dict[str, Any]],
        ) -> dict[str, Any]:
            return {
                "index": len(claims),
                "kind": kind,
                "status": status,
                "reason": reason,
                "text": text,
                "excerpt": _excerpt(unit),
                "evidence_ids": list(unit_evidence_ids),
                "unknown_evidence_ids": list(unit_unknown_ids),
                "unresolved_evidence_ids": list(unresolved_ids),
                "urls": list(unit_urls),
                "unknown_urls": list(unit_unknown_urls),
                "source_indices": list(source_indices),
                "source_checks": source_checks,
            }

        for _, kind, text in assertions:
            checks = build_source_checks(kind, text)
            found_values = [check["found"] for check in checks]
            if unit_unknown_ids:
                status, reason = "flagged", "unknown_evidence_id"
            elif unit_unknown_urls:
                status, reason = "flagged", "unknown_url"
            elif any(not check["fetched"] for check in checks):
                status, reason = "flagged", "unfetched_source"
            elif not unit_evidence_ids and not unit_urls:
                status, reason = "flagged", "uncited_claim"
            elif unresolved_ids:
                status, reason = "flagged", "unresolved_evidence"
            elif not checks:
                status, reason = "flagged", "uncited_claim"
            elif all(value is True for value in found_values):
                status, reason = "verified", "matched"
            elif any(value is True for value in found_values):
                status, reason = "flagged", "partial_match"
            else:
                status, reason = "flagged", "not_found"
            claims.append(make_claim(kind, status, reason, text, checks))

        if not assertions and unit_unknown_ids:
            ref_text = " ".join(f"[{cid}]" for cid in unit_unknown_ids)
            claims.append(make_claim("evidence_ref", "flagged", "unknown_evidence_id", ref_text, []))

    verified_claims = sum(1 for claim in claims if claim["status"] == "verified")
    flagged_claims = sum(1 for claim in claims if claim["status"] == "flagged")
    total_claims = verified_claims + flagged_claims
    pass_rate = verified_claims / total_claims if total_claims else 0.0
    success = (
        verified_claims > 0
        and flagged_claims == 0
        and not unknown_urls
        and not unfetched_urls
        and not unknown_evidence_ids
    )
    return {
        "success": success,
        "passRate": pass_rate,
        "verifiedClaims": verified_claims,
        "flaggedClaims": flagged_claims,
        "totalClaims": total_claims,
        "unknownUrls": unknown_urls,
        "unfetchedUrls": unfetched_urls,
        "unknownEvidenceIds": unknown_evidence_ids,
        "claims": claims,
        "sourceCount": len(source_list),
        "urlsChecked": len(report_urls_seen),
    }
