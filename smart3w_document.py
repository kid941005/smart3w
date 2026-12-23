#!/usr/bin/env python3
"""PDF / Office 文档解析，统一输出 Markdown。

支持的格式：
- PDF（优先 Rust 后端，回退 pypdf/pdfplumber；可选 tesseract OCR 仅补齐低文字/扫描页）
- DOCX（python-docx + OOXML 关系/样式解析：超链接、列表、代码块、多节页眉页脚、批注、脚注/尾注、合并单元格）
- XLSX（优先 Rust 后端，回退 openpyxl）
- PPTX（python-pptx）
- CSV（优先 Rust 后端，回退标准库 csv）

旧版二进制 .doc/.xls/.ppt 不在支持范围内，会给出明确错误，而不是把二进制当网页压缩。

PDF OCR（可选，失败安全；不安装/不配置 tesseract 时保持原有文本提取行为）：
- 仅对提取字符数（去掉空白）低于阈值的页面 OCR，已有文字优先保留；OCR 结果按原页序填回。
- 环境变量：
  - SMART3W_OCR_ENABLED=1/0（默认 1；设为 0/false/no/off 关闭 OCR）
  - SMART3W_TESSERACT_CMD=tesseract 可执行文件路径（.exe/.cmd/.bat/.py 或 PATH 上的名称）；
    未设置时在 PATH 中查找 tesseract
  - SMART3W_OCR_LANG=tesseract 语言（默认 eng，如 chi_sim+eng；仅允许字母/数字/_/+.-）
  - SMART3W_OCR_MAX_PAGES=单文档最多尝试 OCR 的页数（默认 20，范围 1..500）
  - SMART3W_OCR_PAGE_TIMEOUT=单页 OCR 超时秒数（默认 30，必须 >0）
  - SMART3W_OCR_RENDER_DPI=页面渲染 DPI（默认 200，限制在 72..400）
  - SMART3W_OCR_MIN_TEXT_CHARS=触发 OCR 的可见字符阈值（默认 20，0 表示仅空白页）
- 不经过 shell；tesseract 以参数列表启动，只接受环境变量中的可执行路径/命令名。
- OCR 引擎缺失时：扫描件仍抛原有“需要 OCR”的 DocumentError，混合 PDF 仍返回已有文本；
  metadata 记录 ocr_available=false / ocr_skipped。OCR 单页失败/超时不影响其他页与已有文本。
- OCR 相关 metadata（PDF）：ocr_pages（成功并入文本的页数）、ocr_attempted、ocr_failed、
  ocr_skipped（未尝试的低文字页）、ocr_empty（识别为空的页，仅大于 0 时出现）、
  ocr_errors（错误摘要列表，仅失败时出现）、ocr_available（仅存在低文字页时出现）。
"""
from __future__ import annotations

import csv as _csv
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

__all__ = [
    "DocumentError",
    "NotADocument",
    "detect_kind",
    "extract_document_file",
]

_CONTENT_TYPE_KIND = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/msword": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.ms-powerpoint": "ppt",
    "text/csv": "csv",
    "application/csv": "csv",
}

_EXTENSION_KIND = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".pptx": "pptx",
    ".doc": "doc",
    ".xls": "xls",
    ".ppt": "ppt",
    ".csv": "csv",
}

_MAX_ZIP_ENTRIES = 10_000
_CELL_RE = re.compile(r"^([A-Z]+)(\d+)$")
_DIMENSION_RE = re.compile(r"^([A-Z]+\d+)(?::([A-Z]+\d+))?$")


class NotADocument(Exception):
    """目标不是可识别的文档格式。"""


class DocumentError(RuntimeError):
    """文档已识别但解析失败。"""


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _max_document_bytes() -> int:
    """文档解析输入上限；非正整数回退 50MB，避免超大文件读满内存。"""
    return _env_int("SMART3W_MAX_DOCUMENT_BYTES", 50 * 1024 * 1024)


def _max_document_text_bytes() -> int:
    """解析后 Markdown 文本上限；防止小输入放大成超大输出。"""
    return _env_int("SMART3W_MAX_DOCUMENT_TEXT_BYTES", 10 * 1024 * 1024)


def _max_table_cells() -> int:
    return _env_int("SMART3W_MAX_TABLE_CELLS", 2_000_000)


def _max_table_columns() -> int:
    return _env_int("SMART3W_MAX_TABLE_COLUMNS", 10_000)


def _max_table_rows() -> int:
    return _env_int("SMART3W_MAX_TABLE_ROWS", 500_000)


def _max_uncompressed_document_bytes() -> int:
    """Office ZIP 文档解压后总大小上限；非正整数回退 200MB。"""
    return _env_int("SMART3W_MAX_UNCOMPRESSED_DOCUMENT_BYTES", 200 * 1024 * 1024)


def _truncate_text(text: str, max_bytes: int) -> tuple[str, bool]:
    """按 UTF-8 字节数截断，避免截断在多字节字符中间。"""
    encoded = text.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return text, False
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return truncated, True


def _content_type_base(content_type: str) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _url_suffix(url: str) -> str:
    path = (url or "").split("#", 1)[0].split("?", 1)[0]
    return Path(path).suffix.lower()


def _check_zip_infos(infos: list[zipfile.ZipInfo]) -> None:
    """检查条目数与解压后总量；超限抛 DocumentError。"""
    if len(infos) > _MAX_ZIP_ENTRIES:
        raise DocumentError(f"Office 文档条目过多（{len(infos)} > {_MAX_ZIP_ENTRIES}）")
    total = sum(info.file_size for info in infos)
    limit = _max_uncompressed_document_bytes()
    if total > limit:
        raise DocumentError(f"文档解压后过大（{total} 字节，上限 {limit} 字节）")


def _check_zip_safety(path: Path) -> None:
    """在解析 Office ZIP 文档前检查条目数与解压后总量，防止 ZIP 炸弹。"""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except (OSError, zipfile.BadZipFile) as exc:
        raise DocumentError(f"无法读取 Office 文档: {exc}") from exc
    _check_zip_infos(infos)


def _zip_kind(path: Path) -> str | None:
    # 安全检查必须在 namelist() 之前：否则超大 ZIP 会先被完整枚举。
    # 仅文件头像 ZIP 但实际损坏（BadZipFile）时回退到 Content-Type/扩展名判断。
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            _check_zip_infos(infos)
            names = set(archive.namelist())
    except (OSError, zipfile.BadZipFile):
        return None
    if "word/document.xml" in names or any(name.startswith("word/") for name in names):
        return "docx"
    if "xl/workbook.xml" in names or any(name.startswith("xl/") for name in names):
        return "xlsx"
    if "ppt/presentation.xml" in names or any(name.startswith("ppt/") for name in names):
        return "pptx"
    return None


def detect_kind(path: str | Path, content_type: str = "", url: str = "") -> str | None:
    """按文件头、Content-Type、URL 扩展名识别文档类型；非文档返回 None。"""
    source = Path(path)
    try:
        with source.open("rb") as handle:
            head = handle.read(512)
    except OSError:
        return None

    # HTML 不能被 Content-Type/扩展名误判为 PDF 等文档；先排除明显 HTML 文档
    probe = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if probe.startswith(b"<!doctype html") or probe.startswith(b"<html"):
        return None

    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        kind = _zip_kind(source)
        if kind:
            return kind

    declared = _CONTENT_TYPE_KIND.get(_content_type_base(content_type))
    if declared:
        return declared
    by_path = _EXTENSION_KIND.get(source.suffix.lower())
    if by_path:
        return by_path
    return _EXTENSION_KIND.get(_url_suffix(url))


def _cell_position(ref: str) -> tuple[int, int] | None:
    match = _CELL_RE.match(ref.strip().upper())
    if not match:
        return None
    letters, digits = match.groups()
    col = 0
    for ch in letters:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return int(digits), col


def _dimension_size(reference: str) -> tuple[int, int] | None:
    match = _DIMENSION_RE.match(reference.strip().upper())
    if not match:
        return None
    start, end = match.groups()
    first = _cell_position(start)
    last = _cell_position(end or start)
    if not first or not last:
        return None
    return max(first[0], last[0]), max(first[1], last[1])


def _table_to_markdown(table: Any, *, kind: str = "表格") -> str:
    """把表格渲染成 Markdown，并对行列数/单元格数/文本字节数设硬上限。

    DOCX/PPTX 表格此前不做任何预算，几百 KB 的文档可放大出数百 MB 文本，
    因此在渲染阶段就按与 XLSX 相同的上限快速失败。
    """
    max_rows = _max_table_rows()
    max_cols = _max_table_columns()
    max_cells = _max_table_cells()
    max_text = _max_document_text_bytes()
    rows: list[list[str]] = []
    cell_count = 0
    text_bytes = 0
    for row_index, row in enumerate(table.rows, 1):
        if row_index > max_rows:
            raise DocumentError(f"{kind}行数超过上限 {max_rows}，已拒绝解析")
        cells = []
        for col_index, cell in enumerate(row.cells, 1):
            if col_index > max_cols:
                raise DocumentError(f"{kind}列数超过上限 {max_cols}，已拒绝解析")
            text = (cell.text or "").strip().replace("|", "\\|").replace("\n", "<br>")
            cell_count += 1
            text_bytes += len(text.encode("utf-8", errors="replace"))
            if cell_count > max_cells:
                raise DocumentError(f"{kind}单元格数超过上限 {max_cells}，已拒绝解析")
            if text_bytes > max_text:
                raise DocumentError(f"{kind}文本超过上限 {max_text} 字节，已拒绝解析")
            cells.append(text)
        if any(cells):
            rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (width - len(row)))
    lines = [
        "| " + " | ".join(rows[0]) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
    return "\n".join(lines)


_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = "{" + _W_NS + "}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

_MONOSPACE_FONTS = {
    "consolas",
    "courier",
    "courier new",
    "monaco",
    "menlo",
    "lucida console",
    "lucida sans typewriter",
    "source code pro",
    "dejavu sans mono",
    "fira code",
    "cascadia code",
    "cascadia mono",
    "jetbrains mono",
    "roboto mono",
    "ubuntu mono",
}


def _local_tag(tag: Any) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _xml_plain_text(element: Any) -> str:
    """提取 XML 片段中的可见文本（用于批注/脚注/尾注等附加部件）。"""
    pieces: list[str] = []
    for node in element.iter():
        tag = _local_tag(node.tag)
        if tag == "t":
            pieces.append(node.text or "")
        elif tag == "tab":
            pieces.append("\t")
        elif tag in {"br", "cr"}:
            pieces.append("\n")
    return "".join(pieces)


def _heading_level(style_name: str, style_id: str) -> int | None:
    probe = f"{style_name} {style_id}"
    if "heading" not in probe.lower() and "\u6807\u9898" not in probe and "\u6a19\u984c" not in probe:
        return None
    match = re.search(r"(\d+)", style_name) or re.search(r"(\d+)", style_id)
    level = int(match.group(1)) if match else 1
    return min(max(level, 1), 6)


def _font_is_monospace(name: str) -> bool:
    lowered = name.strip().lower()
    return lowered in _MONOSPACE_FONTS or "mono" in lowered or "courier" in lowered or "consolas" in lowered


def _load_docx_annotations(path: Path) -> dict[str, dict[str, Any]]:
    """从 DOCX ZIP 读取批注/脚注/尾注 XML；缺失或损坏时静默返回空表。"""
    annotations: dict[str, dict[str, Any]] = {"comments": {}, "footnotes": {}, "endnotes": {}}
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())

            def read_xml(member: str) -> Any | None:
                if member not in names:
                    return None
                try:
                    return ET.fromstring(archive.read(member))
                except (ET.ParseError, KeyError, OSError):
                    return None

            comments_root = read_xml("word/comments.xml")
            if comments_root is not None:
                for item in comments_root.findall(_W + "comment"):
                    cid = item.get(_W + "id")
                    if cid is None:
                        continue
                    text = " ".join(
                        part for part in (_xml_plain_text(p).strip() for p in item.findall(_W + "p")) if part
                    ).strip()
                    if not text:
                        continue
                    author = (item.get(_W + "author") or "").strip()
                    annotations["comments"][cid] = (author, text)

            for member, item_tag, key in (
                ("word/footnotes.xml", "footnote", "footnotes"),
                ("word/endnotes.xml", "endnote", "endnotes"),
            ):
                root = read_xml(member)
                if root is None:
                    continue
                for item in root.findall(_W + item_tag):
                    if (item.get(_W + "type") or "") in {
                        "separator",
                        "continuationSeparator",
                        "continuationNotice",
                    }:
                        continue
                    note_id = item.get(_W + "id")
                    if note_id is None:
                        continue
                    text = " ".join(
                        part for part in (_xml_plain_text(p).strip() for p in item.findall(_W + "p")) if part
                    ).strip()
                    if text:
                        annotations[key][note_id] = text
    except (OSError, zipfile.BadZipFile):
        return annotations
    return annotations


class _DocxNumbering:
    """解析 styles.xml / numbering.xml，识别段落样式继承的列表编号。"""

    def __init__(self, path: Path) -> None:
        self._styles: dict[str, dict[str, Any]] = {}
        self._abstracts: dict[str, dict[int, tuple[int, str]]] = {}
        self._nums: dict[str, str] = {}
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
                for member, parser in (
                    ("word/styles.xml", self._parse_styles),
                    ("word/numbering.xml", self._parse_numbering),
                ):
                    if member not in names:
                        continue
                    try:
                        root = ET.fromstring(archive.read(member))
                    except (ET.ParseError, KeyError, OSError):
                        continue
                    parser(root)
        except (OSError, zipfile.BadZipFile):
            pass

    @staticmethod
    def _parse_numpr(numpr: Any) -> tuple[str | None, int | None]:
        if numpr is None:
            return None, None
        num_id_el = numpr.find(_W + "numId")
        num_id = num_id_el.get(_W + "val") if num_id_el is not None else None
        if num_id == "0":
            num_id = None
        ilvl: int | None = None
        ilvl_el = numpr.find(_W + "ilvl")
        if ilvl_el is not None:
            raw = ilvl_el.get(_W + "val")
            if raw and raw.lstrip("-").isdigit():
                ilvl = max(0, min(int(raw), 8))
        return num_id, ilvl

    def _parse_styles(self, root: Any) -> None:
        for style in root.findall(_W + "style"):
            style_id = style.get(_W + "styleId")
            if not style_id:
                continue
            name_el = style.find(_W + "name")
            name = name_el.get(_W + "val", "") if name_el is not None else ""
            based_el = style.find(_W + "basedOn")
            based_on = based_el.get(_W + "val") if based_el is not None else None
            num_id, ilvl = self._parse_numpr(style.find(_W + "pPr/" + _W + "numPr"))
            self._styles[style_id] = {"name": name, "basedOn": based_on, "numId": num_id, "ilvl": ilvl}

    def _parse_numbering(self, root: Any) -> None:
        for abstract in root.findall(_W + "abstractNum"):
            abstract_id = abstract.get(_W + "abstractNumId")
            if abstract_id is None:
                continue
            levels: dict[int, tuple[int, str]] = {}
            for level_el in abstract.findall(_W + "lvl"):
                raw_ilvl = level_el.get(_W + "ilvl")
                if raw_ilvl is None or not raw_ilvl.lstrip("-").isdigit():
                    continue
                start = 1
                start_el = level_el.find(_W + "start")
                if start_el is not None:
                    raw_start = start_el.get(_W + "val")
                    if raw_start and raw_start.lstrip("-").isdigit():
                        start = int(raw_start)
                fmt_el = level_el.find(_W + "numFmt")
                fmt = fmt_el.get(_W + "val") if fmt_el is not None else "decimal"
                levels[int(raw_ilvl)] = (start, fmt or "decimal")
            self._abstracts[abstract_id] = levels
        for num in root.findall(_W + "num"):
            num_id = num.get(_W + "numId")
            abstract_el = num.find(_W + "abstractNumId")
            if num_id is not None and abstract_el is not None:
                abstract_id = abstract_el.get(_W + "val")
                if abstract_id is not None:
                    self._nums[num_id] = abstract_id

    def style_name(self, style_id: str) -> str:
        record = self._styles.get(style_id)
        return str(record.get("name") or "") if record is not None else ""

    @staticmethod
    def _kind_from_names(values: list[str]) -> str | None:
        joined = " ".join(value for value in values if value).lower()
        if re.search(r"\bbullet\b|project bullet|listbullet|\u9879\u76ee\u7b26\u53f7|\u9805\u76ee\u7b26\u865f", joined):
            return "bullet"
        if re.search(
            r"\bnumber(?:ed|ing)?\b|\bnumbers\b|listnumber|ordered list|\u7f16\u53f7|\u7de8\u865f",
            joined,
        ):
            return "ordered"
        return None

    @staticmethod
    def _style_trailing_level(values: list[str]) -> int | None:
        for value in values:
            match = re.search(r"(?:list\s*(?:bullet|number)|\u9879\u76ee\u7b26\u53f7|\u7de8\u865f|\u7f16\u53f7)\s*(\d+)", value, re.I)
            if match:
                return max(0, min(int(match.group(1)) - 1, 8))
        return None

    def resolve(
        self,
        style_id: str,
        style_name: str,
        explicit_num_id: str | None,
        explicit_ilvl: int | None,
    ) -> tuple[str, int, str, int] | None:
        """返回 (kind, level, counter_key, start) 或 None（非列表段落）。"""
        names: list[str] = [style_name] if style_name else []
        ids: list[str] = [style_id] if style_id else []
        num_id = explicit_num_id
        ilvl = explicit_ilvl
        current = style_id
        seen: set[str] = set()
        while current and current not in seen:
            seen.add(current)
            record = self._styles.get(current)
            if record is None:
                break
            record_name = str(record.get("name") or "")
            if record_name:
                names.append(record_name)
            if num_id is None:
                record_num = record.get("numId")
                if isinstance(record_num, str):
                    num_id = record_num
            if ilvl is None:
                record_ilvl = record.get("ilvl")
                if isinstance(record_ilvl, int):
                    ilvl = record_ilvl
            based_on = record.get("basedOn")
            current = based_on if isinstance(based_on, str) else ""

        style_kind = self._kind_from_names(names + ids)
        levels = self._abstracts.get(self._nums.get(num_id, ""), {}) if num_id else {}
        chosen_level = ilvl if ilvl is not None else self._style_trailing_level(names + ids)
        level = max(0, min(chosen_level if chosen_level is not None else 0, 8))
        level_info = levels.get(level) or levels.get(0)
        if level_info is not None:
            start, fmt = level_info
            kind = "bullet" if fmt == "bullet" else "ordered"
            key = num_id if num_id else f"style:{style_id or style_name}"
            return kind, level, key, start
        if num_id is None and style_kind is None:
            return None
        kind = style_kind or "bullet"
        key = num_id if num_id else f"style:{style_id or style_name}"
        return kind, level, key, 1


class _DocxExtractor:
    """将 DOCX 的正文/页眉页脚/表格渲染为 Markdown，并累计结构保真 metadata。"""

    def __init__(self, numbering: _DocxNumbering, annotations: dict[str, dict[str, Any]]) -> None:
        self.numbering = numbering
        self.comments: dict[str, tuple[str, str]] = annotations.get("comments", {})
        self.footnotes: dict[str, str] = annotations.get("footnotes", {})
        self.endnotes: dict[str, str] = annotations.get("endnotes", {})
        self.stats: dict[str, int] = {
            "paragraphs": 0,
            "tables": 0,
            "headings": 0,
            "hyperlinks": 0,
            "lists": 0,
            "code_blocks": 0,
            "headers": 0,
            "footers": 0,
            "comments": len(self.comments),
            "footnotes": len(self.footnotes),
            "endnotes": len(self.endnotes),
            "merged_cells": 0,
            "sections": 0,
        }
        self.ordered_counts: dict[str, dict[int, int]] = {}

    def _inline(self, element: Any, part: Any) -> str:
        pieces: list[str] = []
        for child in element.iterchildren():
            tag = _local_tag(child.tag)
            if tag == "r":
                pieces.append(self._run(child))
            elif tag == "hyperlink":
                pieces.append(self._hyperlink(child, part))
            elif tag in {"ins", "smartTag", "fldSimple", "sdt", "sdtContent", "customXml", "moveTo"}:
                pieces.append(self._inline(child, part))
        return "".join(pieces)

    def _run(self, run_el: Any) -> str:
        pieces: list[str] = []
        for child in run_el.iterchildren():
            tag = _local_tag(child.tag)
            if tag == "t":
                pieces.append(child.text or "")
            elif tag == "tab":
                pieces.append("\t")
            elif tag in {"br", "cr"}:
                pieces.append("\n")
            elif tag == "noBreakHyphen":
                pieces.append("-")
            elif tag == "footnoteReference":
                note_id = child.get(_W + "id")
                if note_id is not None and note_id in self.footnotes:
                    pieces.append(f"[^fn{note_id}]")
            elif tag == "endnoteReference":
                note_id = child.get(_W + "id")
                if note_id is not None and note_id in self.endnotes:
                    pieces.append(f"[^en{note_id}]")
            elif tag == "commentReference":
                comment_id = child.get(_W + "id")
                if comment_id is not None and comment_id in self.comments:
                    pieces.append(f"[^comment{comment_id}]")
        return "".join(pieces)

    def _hyperlink_target(self, el: Any, part: Any) -> str:
        rid = el.get(_R_ID)
        if rid:
            rel = None
            try:
                rel = part.rels[rid]
            except (KeyError, AttributeError):
                rel = None
            if rel is not None:
                target = str(rel.target_ref or "").strip()
                anchor = el.get(_W + "anchor")
                if target:
                    external = bool(getattr(rel, "is_external", False))
                    if external or target.startswith(("http://", "https://", "mailto:", "ftp://", "file:", "tel:")):
                        return target
                    if anchor:
                        return target + "#" + anchor
                    if target.startswith("#"):
                        return target
        anchor = el.get(_W + "anchor")
        if anchor:
            return "#" + anchor
        return ""

    def _hyperlink(self, el: Any, part: Any) -> str:
        text = self._inline(el, part).strip()
        if not text:
            return ""
        target = self._hyperlink_target(el, part)
        if not target:
            return text
        self.stats["hyperlinks"] += 1
        return f"[{text}]({target})"

    @staticmethod
    def _run_is_monospace(run_el: Any) -> bool:
        rpr = run_el.find(_W + "rPr")
        if rpr is None:
            return False
        rstyle = rpr.find(_W + "rStyle")
        if rstyle is not None:
            style_val = (rstyle.get(_W + "val") or "").lower()
            if "code" in style_val or "verbatim" in style_val:
                return True
        rfonts = rpr.find(_W + "rFonts")
        if rfonts is None:
            return False
        names = [rfonts.get(_W + attr) for attr in ("ascii", "hAnsi", "cs", "eastAsia")]
        fonts = [name for name in names if name]
        return bool(fonts) and all(_font_is_monospace(str(name)) for name in fonts)

    def _paragraph_is_monospace(self, p_el: Any) -> bool:
        runs: list[Any] = []

        def collect(element: Any) -> None:
            for child in element.iterchildren():
                tag = _local_tag(child.tag)
                if tag == "r":
                    runs.append(child)
                elif tag in {"hyperlink", "ins", "smartTag", "fldSimple", "sdt", "sdtContent", "customXml", "moveTo"}:
                    collect(child)

        collect(p_el)
        saw_text = False
        for run_el in runs:
            text = "".join(t.text or "" for t in run_el.iter(_W + "t"))
            if not text.strip():
                continue
            saw_text = True
            if not self._run_is_monospace(run_el):
                return False
        return saw_text

    @staticmethod
    def _style_is_code(style_name: str, style_id: str) -> bool:
        probe = f"{style_name} {style_id}".lower()
        return bool(
            re.search(
                r"(?:^|[^a-z])code(?:[^a-z]|$)|codeblock|codesnippet|sourcecode|htmlcode|preformat|verbatim|\u6e90\u4ee3\u7801|\u539f\u59cb\u7801|\u7a0b\u5f0f\u78bc|\u4ee3\u7801|\u4ee3\u78bc",
                probe,
            )
        )

    def _list_marker(self, kind: str, level: int, key: str, start: int) -> str:
        indent = "  " * level
        if kind == "bullet":
            return indent + "- "
        counts = self.ordered_counts.setdefault(key, {})
        current = counts.get(level)
        current = start if current is None else current + 1
        counts[level] = current
        for existing in list(counts):
            if existing > level:
                del counts[existing]
        return indent + f"{current}. "

    def _paragraph_block(self, p_el: Any, part: Any, *, count_body: bool) -> tuple[str, str] | None:
        inline_text = self._inline(p_el, part)
        plain = inline_text.strip()
        if not plain:
            return None
        pstyle = p_el.find(_W + "pPr/" + _W + "pStyle")
        style_id = (pstyle.get(_W + "val") or "") if pstyle is not None else ""
        style_name = self.numbering.style_name(style_id) if style_id else ""
        if count_body:
            self.stats["paragraphs"] += 1
        heading_level = _heading_level(style_name, style_id)
        if heading_level is not None:
            if count_body:
                self.stats["headings"] += 1
            return "markdown", "#" * heading_level + " " + plain.replace("\n", " ")
        if self._style_is_code(style_name, style_id) or self._paragraph_is_monospace(p_el):
            content = inline_text.strip("\r\n")
            if not content.strip():
                return None
            return "code", content
        num_id, ilvl = _DocxNumbering._parse_numpr(p_el.find(_W + "pPr/" + _W + "numPr"))
        list_info = self.numbering.resolve(style_id, style_name, num_id, ilvl)
        if list_info is not None:
            kind, level, key, start = list_info
            self.stats["lists"] += 1
            return "markdown", self._list_marker(kind, level, key, start) + plain
        return "markdown", plain

    def _cell_text(self, tc: Any, part: Any) -> str:
        pieces: list[str] = []
        for p_el in tc.findall(_W + "p"):
            text = self._inline(p_el, part).strip()
            if text:
                pieces.append(text)
        return "\n".join(pieces).strip()

    def _table_markdown(self, tbl: Any, part: Any) -> str:
        max_rows = _max_table_rows()
        max_cols = _max_table_columns()
        max_cells = _max_table_cells()
        max_text = _max_document_text_bytes()
        trs = tbl.findall(_W + "tr")
        if len(trs) > max_rows:
            raise DocumentError(f"DOCX 表格行数超过上限 {max_rows}，已拒绝解析")
        row_specs: list[list[tuple[Any, int, str | None]]] = []
        width = 0
        for tr in trs:
            specs: list[tuple[Any, int, str | None]] = []
            row_width = 0
            for tc in tr.findall(_W + "tc"):
                span = 1
                vmerge: str | None = None
                tcpr = tc.find(_W + "tcPr")
                if tcpr is not None:
                    grid_span = tcpr.find(_W + "gridSpan")
                    if grid_span is not None:
                        raw_span = grid_span.get(_W + "val")
                        if raw_span and raw_span.lstrip("-").isdigit():
                            span = max(1, int(raw_span))
                    vm = tcpr.find(_W + "vMerge")
                    if vm is not None:
                        vmerge = vm.get(_W + "val") or "continue"
                specs.append((tc, span, vmerge))
                row_width += span
            row_specs.append(specs)
            width = max(width, row_width)
        if width == 0:
            return ""
        if width > max_cols:
            raise DocumentError(f"DOCX 表格列数超过上限 {max_cols}，已拒绝解析")
        if len(row_specs) * width > max_cells:
            raise DocumentError(f"DOCX 表格单元格数超过上限 {max_cells}，已拒绝解析")
        rows: list[list[str]] = []
        total_bytes = 0
        for specs in row_specs:
            row = [""] * width
            col = 0
            for tc, span, vmerge in specs:
                span = min(span, width - col) if col < width else 0
                raw_text = self._cell_text(tc, part).strip()
                text = raw_text.replace("|", "\\|").replace("\n", "<br>")
                if span > 1:
                    self.stats["merged_cells"] += 1
                if vmerge == "restart":
                    self.stats["merged_cells"] += 1
                if span > 0:
                    if vmerge == "continue":
                        for offset in range(span):
                            row[col + offset] = "↑" if offset == 0 else ""
                    else:
                        row[col] = text
                        for offset in range(1, span):
                            row[col + offset] = ""
                    col += span
            total_bytes += sum(len(cell.encode("utf-8", errors="replace")) for cell in row)
            if total_bytes > max_text:
                raise DocumentError(f"DOCX 表格文本超过上限 {max_text} 字节，已拒绝解析")
            if any(cell.strip() for cell in row):
                rows.append(row)
        if not rows:
            return ""
        lines = [
            "| " + " | ".join(rows[0]) + " |",
            "| " + " | ".join(["---"] * width) + " |",
        ]
        lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
        return "\n".join(lines)

    def _collect_raw_blocks(self, root: Any, part: Any, *, count_body: bool) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        for child in root.iterchildren():
            tag = _local_tag(child.tag)
            if tag == "p":
                block = self._paragraph_block(child, part, count_body=count_body)
                if block is not None:
                    result.append(block)
            elif tag == "tbl":
                if count_body:
                    self.stats["tables"] += 1
                markdown = self._table_markdown(child, part)
                if markdown:
                    result.append(("markdown", markdown))
            elif tag in {"sdt", "customXml"}:
                content = child.find(_W + "sdtContent") if tag == "sdt" else child
                if content is not None:
                    result.extend(self._collect_raw_blocks(content, part, count_body=count_body))
        return result

    def _code_block(self, content: str) -> str:
        fence = "```"
        while fence in content:
            fence += "`"
        self.stats["code_blocks"] += 1
        return f"{fence}\n{content}\n{fence}"

    def render_blocks(self, root: Any, part: Any, *, count_body: bool) -> str:
        raw_blocks = self._collect_raw_blocks(root, part, count_body=count_body)
        output: list[str] = []
        for kind, text in raw_blocks:
            if kind == "code":
                output.append(self._code_block(text))
            else:
                output.append(text)
        return "\n\n".join(output)


def _docx_to_markdown(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover - 环境缺失时提示明确
        raise DocumentError("解析 DOCX 需要 python-docx，请安装 python-docx") from exc
    try:
        document = Document(str(path))
    except Exception as exc:
        raise DocumentError(f"DOCX 解析失败: {exc}") from exc

    numbering = _DocxNumbering(path)
    annotations = _load_docx_annotations(path)
    extractor = _DocxExtractor(numbering, annotations)
    blocks: list[str] = []
    body_markdown = extractor.render_blocks(document.element.body, document.part, count_body=True)
    if body_markdown:
        blocks.append(body_markdown)

    headers: list[str] = []
    footers: list[str] = []
    seen_headers: set[str] = set()
    seen_footers: set[str] = set()
    for section in document.sections:
        extractor.stats["sections"] += 1
        sect_pr = section._sectPr
        for ref in sect_pr.iterchildren():
            tag = _local_tag(ref.tag)
            if tag not in {"headerReference", "footerReference"}:
                continue
            rid = ref.get(_R_ID)
            if not rid:
                continue
            try:
                target_part = document.part.related_parts[rid]
            except (KeyError, AttributeError):
                continue
            element = getattr(target_part, "element", None)
            if element is None:
                continue
            rendered = extractor.render_blocks(element, target_part, count_body=False).strip()
            if not rendered:
                continue
            if tag == "headerReference":
                if rendered not in seen_headers:
                    seen_headers.add(rendered)
                    headers.append(rendered)
            else:
                if rendered not in seen_footers:
                    seen_footers.add(rendered)
                    footers.append(rendered)
    extractor.stats["headers"] = len(headers)
    extractor.stats["footers"] = len(footers)
    if headers:
        blocks.append("## Header\n\n" + "\n\n".join(headers))
    if footers:
        blocks.append("## Footer\n\n" + "\n\n".join(footers))

    note_lines: list[str] = []
    for note_id, text in extractor.footnotes.items():
        note_lines.append(f"[^fn{note_id}]: {text}")
    for note_id, text in extractor.endnotes.items():
        note_lines.append(f"[^en{note_id}]: {text}")
    for comment_id, (author, text) in extractor.comments.items():
        suffix = f" — {author}" if author else ""
        note_lines.append(f"[^comment{comment_id}]: {text}{suffix}")
    if note_lines:
        blocks.append("\n".join(note_lines))
    return "\n\n".join(blocks), dict(extractor.stats)


_OCR_DEFAULT_MIN_TEXT_CHARS = 20
_OCR_DEFAULT_MAX_PAGES = 20
_OCR_MAX_PAGES_LIMIT = 500
_OCR_DEFAULT_PAGE_TIMEOUT = 30.0
_OCR_DEFAULT_RENDER_DPI = 200
_OCR_MIN_RENDER_DPI = 72
_OCR_MAX_RENDER_DPI = 400
_OCR_LANG_RE = re.compile(r"[A-Za-z0-9_+.-]+")


class _OcrError(RuntimeError):
    """OCR 单页渲染/子进程调用失败；由 PDF 流程捕获并按页降级。"""


def _ocr_enabled() -> bool:
    raw = os.environ.get("SMART3W_OCR_ENABLED")
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _ocr_max_pages() -> int:
    raw = os.environ.get("SMART3W_OCR_MAX_PAGES")
    if raw is None:
        return _OCR_DEFAULT_MAX_PAGES
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return _OCR_DEFAULT_MAX_PAGES
    return max(1, min(value, _OCR_MAX_PAGES_LIMIT))


def _ocr_page_timeout() -> float:
    raw = os.environ.get("SMART3W_OCR_PAGE_TIMEOUT")
    if raw is None:
        return _OCR_DEFAULT_PAGE_TIMEOUT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return _OCR_DEFAULT_PAGE_TIMEOUT
    if value != value or value <= 0 or value == float("inf"):
        return _OCR_DEFAULT_PAGE_TIMEOUT
    return value


def _ocr_render_dpi() -> int:
    raw = os.environ.get("SMART3W_OCR_RENDER_DPI")
    if raw is None:
        return _OCR_DEFAULT_RENDER_DPI
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return _OCR_DEFAULT_RENDER_DPI
    return max(_OCR_MIN_RENDER_DPI, min(value, _OCR_MAX_RENDER_DPI))


def _ocr_lang() -> str:
    raw = os.environ.get("SMART3W_OCR_LANG")
    if raw is None:
        return "eng"
    value = raw.strip()
    if not value or _OCR_LANG_RE.fullmatch(value) is None:
        return "eng"
    return value


def _ocr_min_text_chars() -> int:
    raw = os.environ.get("SMART3W_OCR_MIN_TEXT_CHARS")
    if raw is None:
        return _OCR_DEFAULT_MIN_TEXT_CHARS
    try:
        value = int(raw.strip())
    except (TypeError, ValueError):
        return _OCR_DEFAULT_MIN_TEXT_CHARS
    if value < 0:
        return _OCR_DEFAULT_MIN_TEXT_CHARS
    return min(value, 1_000_000)


def _visible_char_count(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _ocr_command_for_path(path: Path) -> list[str]:
    suffix = path.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(path)]
    if suffix in {".cmd", ".bat"}:
        if os.name == "nt":
            comspec = os.environ.get("COMSPEC") or "cmd.exe"
            return [comspec, "/d", "/c", str(path)]
        return [str(path)]
    return [str(path)]


def _resolve_tesseract_command() -> list[str] | None:
    """只按环境变量或 PATH 解析可执行文件，不解析/执行用户 shell 命令串。"""
    configured = (os.environ.get("SMART3W_TESSERACT_CMD") or "").strip()
    if configured:
        candidate = Path(os.path.expanduser(configured))
        try:
            if candidate.is_file():
                return _ocr_command_for_path(candidate)
        except OSError:
            pass
        found = shutil.which(configured)
        if found:
            return _ocr_command_for_path(Path(found))
        return None
    found = shutil.which("tesseract")
    if found:
        return _ocr_command_for_path(Path(found))
    return None


def _kill_ocr_process_tree(proc: Any) -> None:
    try:
        if os.name == "nt":
            kwargs: dict[str, Any] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "timeout": 5,
                "check": False,
            }
            creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if creationflags:
                kwargs["creationflags"] = creationflags
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], **kwargs)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_tesseract(image_path: str, command: list[str], *, lang: str, timeout: float) -> str:
    """调用 tesseract 识别单页 PNG；不经过 shell，超时终止进程树并抛 _OcrError。"""
    argv = [*command, str(image_path), "stdout", "-l", lang]
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if creationflags:
            kwargs["creationflags"] = creationflags
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **kwargs,
        )
    except OSError as exc:
        raise _OcrError(f"OCR 启动失败: {exc}") from exc
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_ocr_process_tree(proc)
        try:
            proc.communicate(timeout=2)
        except (subprocess.TimeoutExpired, OSError):
            pass
        raise _OcrError(f"OCR 超时（>{timeout:g}s）") from exc
    except BaseException:
        _kill_ocr_process_tree(proc)
        raise
    if proc.returncode != 0:
        detail = (stderr or b"").decode("utf-8", errors="replace").strip()
        suffix = f": {detail[:200]}" if detail else ""
        raise _OcrError(f"OCR 进程退出码 {proc.returncode}{suffix}")
    return (stdout or b"").decode("utf-8", errors="replace")


def _render_pdf_page_png(path: Path, page_index: int, output_path: Path, dpi: int) -> None:
    """把 PDF 单页渲染为 PNG；优先 pypdfium2，回退 pdfplumber。"""
    Pdfium: Any = None
    try:
        import pypdfium2 as _ImportedPdfium
        Pdfium = _ImportedPdfium
    except ImportError:
        pass
    if Pdfium is not None:
        document = Pdfium.PdfDocument(str(path))
        try:
            page = document[page_index]
            try:
                bitmap = page.render(scale=dpi / 72.0)
                try:
                    image = bitmap.to_pil()
                    image.save(str(output_path), format="PNG")
                finally:
                    bitmap.close()
            finally:
                page.close()
        finally:
            document.close()
        return
    try:
        import pdfplumber
    except ImportError as exc:
        raise _OcrError("缺少 PDF 页面渲染依赖（需要 pypdfium2 或 pdfplumber）") from exc
    with pdfplumber.open(str(path)) as pdf:
        page = pdf.pages[page_index]
        image = page.to_image(resolution=dpi)
        image.original.save(str(output_path), format="PNG")


def _cleanup_ocr_tempdir(temp_dir: str) -> None:
    """清理 OCR 临时目录；Windows 文件短暂占用时重试，失败安全不掩盖主流程。"""
    for _ in range(3):
        try:
            shutil.rmtree(temp_dir)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.05)
    shutil.rmtree(temp_dir, ignore_errors=True)


def _normalize_ocr_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _merge_page_text(existing: str, ocr_text: str) -> str:
    existing = existing.strip()
    ocr_text = ocr_text.strip()
    if not existing:
        return ocr_text
    if not ocr_text:
        return existing
    norm_existing = _normalize_ocr_whitespace(existing)
    norm_ocr = _normalize_ocr_whitespace(ocr_text)
    if norm_existing and norm_existing in norm_ocr:
        return ocr_text
    if norm_ocr and norm_ocr in norm_existing:
        return existing
    return existing + "\n\n" + ocr_text


def _pdf_page_texts(path: Path) -> list[str]:
    """按原始页序提取 PDF 文本；优先 pypdf，异常页/读取失败回退 pdfplumber。"""
    pypdf_texts: list[str] | None = None
    pypdf_error: Exception | None = None
    PdfReader: Any = None
    try:
        from pypdf import PdfReader as _ImportedPdfReader
        PdfReader = _ImportedPdfReader
    except ImportError:
        pass

    if PdfReader is not None:
        try:
            texts: list[str] = []
            failed_pages = 0
            reader = PdfReader(str(path))
            if reader.is_encrypted:
                try:
                    decrypted = reader.decrypt("")
                except Exception as exc:
                    raise DocumentError("PDF 已加密，无法解析") from exc
                if not decrypted:
                    raise DocumentError("PDF 已加密，无法解析")
            for page in reader.pages:
                try:
                    page_text = (page.extract_text() or "").strip()
                except Exception:
                    page_text = ""
                    failed_pages += 1
                texts.append(page_text)
            if not failed_pages:
                return texts
            # 任一本页提取异常：保留部分结果并交由 pdfplumber 完整重试
            pypdf_texts = texts
        except DocumentError:
            raise
        except Exception as exc:
            pypdf_error = exc

    try:
        import pdfplumber
    except ImportError as exc:
        if pypdf_texts is not None:
            return pypdf_texts
        if pypdf_error is not None:
            raise DocumentError(f"PDF 解析失败: {pypdf_error}") from pypdf_error
        raise DocumentError("解析 PDF 需要 pypdf 或 pdfplumber，请安装 pypdf") from exc
    try:
        with pdfplumber.open(str(path)) as pdf:
            return [((page.extract_text() or "").strip()) for page in pdf.pages]
    except Exception as exc:
        if pypdf_texts is not None:
            return pypdf_texts
        raise DocumentError(f"PDF 解析失败: {exc}") from exc


def _pdf_to_markdown(path: Path) -> tuple[str, dict[str, Any]]:
    max_text = _max_document_text_bytes()
    page_texts = _pdf_page_texts(path)
    meta: dict[str, Any] = {"pages": len(page_texts)}
    min_chars = _ocr_min_text_chars()
    low_pages = [index for index, text in enumerate(page_texts) if _visible_char_count(text) < min_chars]
    if low_pages:
        enabled = _ocr_enabled()
        command = _resolve_tesseract_command()
        meta["ocr_available"] = command is not None
        max_pages = _ocr_max_pages()
        page_timeout = _ocr_page_timeout()
        dpi = _ocr_render_dpi()
        lang = _ocr_lang()
        attempted = 0
        failed = 0
        ocr_pages = 0
        ocr_empty = 0
        skipped = 0
        errors: list[str] = []
        if not enabled or command is None:
            skipped = len(low_pages)
        else:
            temp_dir: str | None
            try:
                temp_dir = tempfile.mkdtemp(prefix="smart3w-ocr-")
            except OSError as exc:
                temp_dir = None
                skipped = len(low_pages)
                errors.append(f"OCR 临时目录创建失败: {exc}")
            if temp_dir is not None:
                try:
                    for position, page_index in enumerate(low_pages):
                        if attempted >= max_pages:
                            skipped = len(low_pages) - position
                            break
                        attempted += 1
                        png_path = Path(temp_dir) / f"page-{page_index + 1:05d}.png"
                        try:
                            try:
                                _render_pdf_page_png(path, page_index, png_path, dpi)
                                ocr_text = _run_tesseract(
                                    str(png_path), command, lang=lang, timeout=page_timeout
                                )
                            finally:
                                try:
                                    png_path.unlink(missing_ok=True)
                                except OSError:
                                    pass
                            cleaned = ocr_text.replace("\r\n", "\n").replace("\r", "\n").strip()
                            if not cleaned:
                                ocr_empty += 1
                                continue
                            page_texts[page_index] = _merge_page_text(page_texts[page_index], cleaned)
                            ocr_pages += 1
                        except Exception as exc:
                            failed += 1
                            if len(errors) < 20:
                                errors.append(f"第 {page_index + 1} 页: {exc}")
                finally:
                    _cleanup_ocr_tempdir(temp_dir)
        meta["ocr_attempted"] = attempted
        meta["ocr_pages"] = ocr_pages
        meta["ocr_failed"] = failed
        meta["ocr_skipped"] = skipped
        if ocr_empty:
            meta["ocr_empty"] = ocr_empty
        if errors:
            meta["ocr_errors"] = errors

    text = "\n\n".join(page for page in page_texts if page)
    text, cut = _truncate_text(text, max_text)
    if cut:
        meta["truncated"] = True
    return text, meta


def _xlsx_to_markdown(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover
        raise DocumentError("解析 XLSX 需要 openpyxl，请安装 openpyxl") from exc

    blocks: list[str] = []
    sheets: list[str] = []
    max_text = _max_document_text_bytes()
    max_rows = _max_table_rows()
    max_cols = _max_table_columns()
    max_cells = _max_table_cells()
    total_bytes = 0
    truncated = False
    try:
        workbook = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    except Exception as exc:
        raise DocumentError(f"XLSX 解析失败: {exc}") from exc
    try:
        for worksheet in workbook.worksheets:
            try:
                dimension = worksheet.calculate_dimension()
            except Exception:
                dimension = ""
            size = _dimension_size(dimension) if dimension else None
            if size and (
                size[0] > max_rows
                or size[1] > max_cols
                or size[0] * size[1] > max_cells
            ):
                raise DocumentError(
                    f"XLSX 工作表过大（{worksheet.title}: {size[0]} 行 x {size[1]} 列）"
                )
            rows: list[list[str]] = []
            cell_count = 0
            for row in worksheet.iter_rows(values_only=True):
                if len(rows) >= max_rows:
                    truncated = True
                    break
                values = ["" if value is None else str(value) for value in row]
                while values and not values[-1]:
                    values.pop()
                if any(values):
                    if len(values) > max_cols:
                        raise DocumentError(
                            f"XLSX 工作表列数过多（{worksheet.title}: {len(values)} > {max_cols}）"
                        )
                    cell_count += len(values)
                    if cell_count > max_cells:
                        raise DocumentError(
                            f"XLSX 工作表单元格过多（{worksheet.title}: 超过 {max_cells}）"
                        )
                    rows.append([value.replace("|", "\\|").replace("\n", "<br>") for value in values])
            if not rows:
                continue
            width = max(len(row) for row in rows)
            for row in rows:
                row.extend([""] * (width - len(row)))
            lines = [
                "| " + " | ".join(rows[0]) + " |",
                "| " + " | ".join(["---"] * width) + " |",
            ]
            lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
            block = f"## {worksheet.title}\n\n" + "\n".join(lines)
            total_bytes += len(block.encode("utf-8", errors="replace"))
            if total_bytes > max_text:
                truncated = True
                break
            blocks.append(block)
            sheets.append(worksheet.title)
    finally:
        workbook.close()
    markdown = "\n\n".join(blocks)
    meta: dict[str, Any] = {"sheets": sheets}
    if truncated:
        meta["truncated"] = True
    return markdown, meta


def _pptx_to_markdown(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        from pptx import Presentation
    except ImportError as exc:  # pragma: no cover
        raise DocumentError("解析 PPTX 需要 python-pptx，请安装 python-pptx") from exc

    try:
        presentation = Presentation(str(path))
    except Exception as exc:
        raise DocumentError(f"PPTX 解析失败: {exc}") from exc

    max_text = _max_document_text_bytes()
    slides: list[str] = []
    total_bytes = 0
    truncated = False
    for index, slide in enumerate(presentation.slides, 1):
        parts: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                text = "\n".join(
                    paragraph.text
                    for paragraph in shape.text_frame.paragraphs
                    if (paragraph.text or "").strip()
                ).strip()
                if text:
                    parts.append(text)
            if getattr(shape, "has_table", False):
                markdown = _table_to_markdown(shape.table, kind="PPTX 表格")
                if markdown:
                    parts.append(markdown)
        if slide.has_notes_slide:
            notes = (slide.notes_slide.notes_text_frame.text or "").strip()
            if notes:
                parts.append("Notes:\n" + notes)
        body = "\n\n".join(parts)
        block = f"## Slide {index}\n\n{body}" if body else f"## Slide {index}"
        total_bytes += len(block.encode("utf-8", errors="replace"))
        if total_bytes > max_text:
            truncated = True
            break
        slides.append(block)
    meta: dict[str, Any] = {"slides": len(slides)}
    if truncated:
        meta["truncated"] = True
    return "\n\n".join(slides), meta


_CSV_ENCODINGS = ("utf-8-sig", "gb18030", "big5", "shift_jis", "cp1252")


def _decode_csv(raw: bytes) -> str:
    # BOM 明确的编码优先，避免探测被短样本误导。
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    # 优先用 charset-normalizer 做编码探测；限定候选集，防止把 GBK 误判成
    # CP949/EUC-JP 等同样能解码但语义错误的编码。未安装时回退常见编码。
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(raw, cp_isolation=list(_CSV_ENCODINGS)).best()
        if best is not None:
            return str(best)
    except Exception:
        pass
    for encoding in _CSV_ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8-sig", errors="replace")


def _csv_to_markdown(path: Path) -> tuple[str, dict[str, Any]]:
    max_text = _max_document_text_bytes()
    max_rows = _max_table_rows()
    max_cols = _max_table_columns()
    max_cells = _max_table_cells()
    try:
        raw = path.read_bytes()
    except OSError as exc:  # pragma: no cover
        raise DocumentError(f"CSV 解析失败: {exc}") from exc
    text = _decode_csv(raw)
    rows: list[list[str]] = []
    cell_count = 0
    truncated = False
    for record in _csv.reader(io.StringIO(text)):
        if len(rows) >= max_rows:
            truncated = True
            break
        if len(record) > max_cols:
            raise DocumentError(f"CSV 列数过多（{len(record)} > {max_cols}）")
        values = [value.replace("|", "\\|").replace("\n", "<br>") for value in record]
        while values and not values[-1]:
            values.pop()
        if any(values):
            cell_count += len(values)
            if cell_count > max_cells:
                raise DocumentError(f"CSV 单元格过多（超过 {max_cells}）")
            rows.append(values)
    if not rows:
        raise DocumentError("CSV 未提取到内容")
    width = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (width - len(row)))
    lines = [
        "| " + " | ".join(rows[0]) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
    markdown, cut = _truncate_text("\n".join(lines), max_text)
    meta: dict[str, Any] = {"rows": len(rows) - 1}
    if truncated or cut:
        meta["truncated"] = True
    return markdown, meta


def _extract_with_rust(kind: str, path: Path) -> tuple[str, dict[str, Any]] | None:
    """尝试用 Rust 后端解析文档；不可用或失败时返回 None，由调用方回退纯 Python。"""
    try:
        import smart3w_rust
    except Exception:
        return None
    if not smart3w_rust.available():
        return None
    if kind not in ("pdf", "xlsx", "csv"):
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if kind == "pdf":
        pdf_result = smart3w_rust.pdf_to_markdown(data)
        if pdf_result:
            markdown, pages = pdf_result
            return markdown, {"pages": pages}
    elif kind == "xlsx":
        xlsx_result = smart3w_rust.xlsx_to_markdown(data)
        if xlsx_result:
            markdown, sheets = xlsx_result
            return markdown, {"sheets": sheets}
    elif kind == "csv":
        csv_result = smart3w_rust.csv_to_markdown(data)
        if csv_result:
            markdown, rows = csv_result
            return markdown, {"rows": rows}
    return None


_EXTRACTORS = {
    "docx": _docx_to_markdown,
    "xlsx": _xlsx_to_markdown,
    "pptx": _pptx_to_markdown,
    "csv": _csv_to_markdown,
}


def extract_document_file(
    path: str | Path,
    content_type: str = "",
    url: str = "",
) -> dict[str, Any]:
    """解析一个文档文件，返回 {kind, markdown, pages?/sheets?/slides?}。

    非文档抛 NotADocument；识别为旧版 Office 或解析失败抛 DocumentError。
    """
    source = Path(path)
    try:
        size = source.stat().st_size
    except OSError as exc:
        raise DocumentError(f"无法读取文档: {exc}") from exc
    limit = _max_document_bytes()
    if size > limit:
        raise DocumentError(f"文档过大（{size} 字节，上限 {limit} 字节）")
    kind = detect_kind(source, content_type=content_type, url=url)
    if kind is None:
        raise NotADocument("不是支持的文档格式")
    if kind in {"doc", "xls", "ppt"}:
        raise DocumentError(f"暂不支持旧版 Office .{kind} 文件，请另存为 .{kind}x 后重试")
    if kind in {"docx", "xlsx", "pptx"}:
        _check_zip_safety(source)

    # OCR 启用且有可用引擎时，PDF 逐页走 Python 文本提取 + OCR，避免 Rust
    # 仅返回文本页或在空文本时提前返回、绕过扫描页 OCR。
    pdf_ocr_active = (
        kind == "pdf" and _ocr_enabled() and _resolve_tesseract_command() is not None
    )
    extracted = None if pdf_ocr_active else _extract_with_rust(kind, source)
    if extracted is not None:
        markdown, meta = extracted
    elif kind == "pdf":
        markdown, meta = _pdf_to_markdown(source)
    else:
        extractor = _EXTRACTORS.get(kind)
        if extractor is None:
            raise NotADocument(f"不支持的文档类型: {kind}")
        markdown, meta = extractor(source)

    markdown = (markdown or "").strip()
    if not markdown:
        ocr_errors = meta.get("ocr_errors")
        detail = ""
        if kind == "pdf" and isinstance(ocr_errors, list) and ocr_errors:
            detail = f": {ocr_errors[0]}"
        raise DocumentError(f"文档未提取到文本（可能是扫描件/纯图片，需要 OCR）{detail}")
    markdown, cut = _truncate_text(markdown, _max_document_text_bytes())
    if cut:
        meta = dict(meta)
        meta["truncated"] = True
    return {"kind": kind, "markdown": markdown, **meta}
