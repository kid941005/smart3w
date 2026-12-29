"""生产文档解析回归：真实 OCR 部署契约、TSV 版面/表格、DOCX 修订与关系定位。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import smart3w_document  # noqa: E402
from smart3w_document import extract_document_file  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
OCR_ENV_VARS = (
    "SMART3W_OCR_ENABLED",
    "SMART3W_TESSERACT_CMD",
    "SMART3W_OCR_LANG",
    "SMART3W_OCR_MAX_PAGES",
    "SMART3W_OCR_PAGE_TIMEOUT",
    "SMART3W_OCR_RENDER_DPI",
    "SMART3W_OCR_MIN_TEXT_CHARS",
)


@pytest.fixture(autouse=True)
def _isolated_ocr_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("PATH", "")
    for name in OCR_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    ocr_tmp = tmp_path / "ocr-tmp"
    ocr_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(ocr_tmp))
    yield ocr_tmp
    assert not list(ocr_tmp.glob("smart3w-ocr-*"))


# ----------------------------- OCR 版面/表格 -----------------------------

TSV_HEADER = "\t".join(
    [
        "level",
        "page_num",
        "block_num",
        "par_num",
        "line_num",
        "word_num",
        "left",
        "top",
        "width",
        "height",
        "conf",
        "text",
    ]
)


def _tsv_word(
    block: int,
    paragraph: int,
    line: int,
    word_no: int,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    *,
    level: int = 5,
    conf: str = "96",
) -> str:
    return "\t".join(
        str(value)
        for value in (
            level,
            1,
            block,
            paragraph,
            line,
            word_no,
            left,
            top,
            width,
            height,
            conf,
            text.strip(),
        )
    )


def _tsv_line(
    block: int,
    paragraph: int,
    line: int,
    left: float,
    top: float,
    height: float,
    words: list[str],
    *,
    char_width: float = 10.0,
    gap: float = 5.0,
) -> list[str]:
    rows: list[str] = []
    x = float(left)
    for offset, text in enumerate(words):
        width = len(text) * char_width
        rows.append(_tsv_word(block, paragraph, line, offset + 1, x, top, width, height, text))
        x += width + gap
    return rows


def _layout_sample_tsv() -> str:
    """真实 Tesseract 几何风格：标题、左右两栏各两段、页底 4x3 表格。"""
    rows: list[str] = [TSV_HEADER]
    rows.extend(_tsv_line(1, 1, 1, 80.0, 50.0, 30.0, ["Quarterly", "Operations", "Review"], char_width=12.0, gap=6.0))
    left_lines = [
        (140.0, ["Left", "column", "first", "line", "describes"]),
        (180.0, ["inventory", "arrivals", "for", "Tuesday", "morning"]),
        (220.0, ["and", "confirms", "the", "delivery", "schedule."]),
        (322.0, ["Second", "left", "paragraph", "follows", "here."]),
    ]
    for line_no, (top, words) in enumerate(left_lines, 1):
        rows.extend(_tsv_line(2, 1, line_no, 70.0, top, 24.0, words))
    right_lines = [
        (140.0, ["Right", "column", "starts", "with", "news"]),
        (180.0, ["about", "regional", "warehouse", "staffing"]),
        (220.0, ["for", "the", "winter", "season."]),
        (280.0, ["Reserve", "capacity", "remains", "stable."]),
    ]
    for line_no, (top, words) in enumerate(right_lines, 1):
        rows.extend(_tsv_line(3, 1, line_no, 600.0, top, 24.0, words))
    table_rows = [
        ["Item", "Qty", "Price"],
        ["Widget Alpha", "12", "$4.50"],
        ["Gadget Beta", "7", "$12.00"],
        ["Service Fee", "1", "$10.00"],
    ]
    column_lefts = [70.0, 360.0, 620.0]
    for row_no, cells in enumerate(table_rows, 1):
        top = 400.0 + (row_no - 1) * 44.0
        for column_no, (left, text) in enumerate(zip(column_lefts, cells), 1):
            rows.append(_tsv_word(10, 1, row_no, column_no, left, top, len(text) * 10.0, 24.0, text))
    return "\n".join(rows) + "\n"


EXPECTED_LAYOUT_MARKDOWN = "\n".join(
    [
        "Quarterly Operations Review",
        "",
        "Left column first line describes",
        "inventory arrivals for Tuesday morning",
        "and confirms the delivery schedule.",
        "",
        "Second left paragraph follows here.",
        "",
        "Right column starts with news",
        "about regional warehouse staffing",
        "for the winter season.",
        "",
        "Reserve capacity remains stable.",
        "",
        "| Item | Qty | Price |",
        "| --- | --- | --- |",
        "| Widget Alpha | 12 | $4.50 |",
        "| Gadget Beta | 7 | $12.00 |",
        "| Service Fee | 1 | $10.00 |",
    ]
)


FAKE_TSV_SCRIPT = """import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
argv = sys.argv[1:]
with open(os.environ["FAKE_OCR_CALLS"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(argv) + chr(10))
if "tessedit_create_tsv=1" in argv:
    mode = os.environ.get("FAKE_TSV_MODE", "ok")
    if mode == "exit":
        sys.stderr.write("synthetic layout failure")
        sys.exit(4)
    if mode == "garbage":
        sys.stdout.write("not a valid tsv" + chr(10) + "still not tsv" + chr(10))
        sys.exit(0)
    sys.stdout.write(os.environ.get("FAKE_OCR_TSV", ""))
    sys.exit(0)
sys.stdout.write(os.environ.get("FAKE_OCR_PLAIN", ""))
"""


def _install_fake_ocr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plain: str,
    tsv: str = "",
    tsv_mode: str = "ok",
) -> Path:
    script = tmp_path / "fake_tesseract.py"
    script.write_text(FAKE_TSV_SCRIPT, encoding="utf-8")
    calls = tmp_path / "ocr-calls.jsonl"
    monkeypatch.setenv("FAKE_OCR_CALLS", str(calls))
    monkeypatch.setenv("FAKE_OCR_PLAIN", plain)
    monkeypatch.setenv("FAKE_OCR_TSV", tsv)
    monkeypatch.setenv("FAKE_TSV_MODE", tsv_mode)
    monkeypatch.setenv("SMART3W_TESSERACT_CMD", str(script))
    monkeypatch.setenv("SMART3W_OCR_LANG", "eng")
    return calls


def _ocr_calls(record: Path) -> list[list[str]]:
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines() if line]


def _write_blank_scan_pdf(path: Path) -> None:
    from PIL import Image

    Image.new("RGB", (1000, 1200), "white").save(path, "PDF", resolution=150.0)


def test_ocr_tsv_layout_orders_columns_and_renders_markdown_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = tmp_path / "layout-scan.pdf"
    _write_blank_scan_pdf(scan)
    calls = _install_fake_ocr(
        tmp_path,
        monkeypatch,
        plain="RAW PLAIN FIRST LINE\nRAW PLAIN SECOND LINE",
        tsv=_layout_sample_tsv(),
    )

    result = extract_document_file(scan)

    assert result["kind"] == "pdf"
    assert result["markdown"] == EXPECTED_LAYOUT_MARKDOWN
    # 标题在双栏之前、左栏完整先于右栏、表格在页底且按 4x3 恢复。
    assert result["markdown"].index("Quarterly") < result["markdown"].index("Left column")
    assert result["markdown"].index("Second left") < result["markdown"].index("Right column")
    assert result["markdown"].index("Reserve capacity") < result["markdown"].index("| Item | Qty | Price |")
    assert result["ocr_attempted"] == 1
    assert result["ocr_pages"] == 1
    assert result["ocr_layout_attempted"] == 1
    assert result["ocr_layout_pages"] == 1
    assert result["ocr_layout_failed"] == 0
    assert result["ocr_layout_columns"] == 2
    assert result["ocr_layout_paragraphs"] == 5
    assert result["ocr_layout_lines"] == 13
    assert result["ocr_layout_tables"] == 1
    assert result["ocr_layout_table_rows"] == 4
    assert result["ocr_layout_table_columns"] == 3
    # 纯文本调用保持原参数；TSV 才附加布局参数。
    recorded = _ocr_calls(calls)
    assert len(recorded) == 2
    assert recorded[0][1:] == ["stdout", "-l", "eng"]
    assert recorded[1][0] == recorded[0][0]
    assert Path(recorded[0][0]).suffix.lower() == ".png"
    assert recorded[1][1:] == ["stdout", "-l", "eng", "-c", "tessedit_create_tsv=1"]


@pytest.mark.parametrize("tsv_mode", ["exit", "garbage", "empty"])
def test_ocr_tsv_layout_failure_preserves_plain_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tsv_mode: str
) -> None:
    scan = tmp_path / "fallback-scan.pdf"
    _write_blank_scan_pdf(scan)
    plain = "RAW PLAIN FIRST LINE\nRAW PLAIN SECOND LINE"
    calls = _install_fake_ocr(tmp_path, monkeypatch, plain=plain, tsv="", tsv_mode=tsv_mode)

    result = extract_document_file(scan)

    assert result["markdown"] == plain
    assert len(_ocr_calls(calls)) == 2
    assert result["ocr_attempted"] == 1
    assert result["ocr_pages"] == 1
    assert result["ocr_failed"] == 0
    assert result["ocr_layout_attempted"] == 1
    assert result["ocr_layout_pages"] == 0
    assert result["ocr_layout_failed"] == 1
    assert result["ocr_layout_tables"] == 0
    assert result["ocr_layout_columns"] == 0


def test_ocr_single_line_plain_output_skips_layout_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan = tmp_path / "plain-scan.pdf"
    _write_blank_scan_pdf(scan)
    calls = _install_fake_ocr(tmp_path, monkeypatch, plain="Single legacy OCR line", tsv="unused")

    result = extract_document_file(scan)

    assert result["markdown"] == "Single legacy OCR line"
    recorded = _ocr_calls(calls)
    assert len(recorded) == 1
    assert recorded[0][1:] == ["stdout", "-l", "eng"]
    assert not any(key.startswith("ocr_layout_") for key in result)


def test_ocr_tsv_parser_ignores_malformed_rows_and_joins_cjk() -> None:
    tsv = "\n".join(
        [
            TSV_HEADER,
            "5\t1\t1\t1\t1\t1\t10\t20\t30\t24\t95\t中文",
            "5\t1\t1\t1\t1\t2\t42\t20\t30\t24\t93\t识别",
            "5\t1\t1\t1\t1\t3\t74\t20\t20\t24\t91\t，",
            "5\t1\t1\t1\t1\t4\t96\t20\t30\t24\t92\t测试",
            "4\t1\t1\t1\t1\t0\t10\t20\t170\t24\t-1\t",
            "5\t1\t1\t1\t1\t1\t10\t20\t0\t24\t95\t零宽",
            "5\t1\t1\t1\t1\t1\t10\t20\t30\t24\tbad\t坏置信度",
            "5\t1\t1\t1",
            "",
        ]
    )

    words = smart3w_document._parse_ocr_tsv_words(tsv)

    assert [word["text"] for word in words] == ["中文", "识别", "，", "测试"]
    assert smart3w_document._join_ocr_words([word["text"] for word in words]) == "中文识别，测试"
    assert smart3w_document._join_ocr_words(["Hello", "world"]) == "Hello world"
    assert smart3w_document._join_ocr_words(["4.", "50", "元"]) == "4.50元"
    assert smart3w_document._join_ocr_words(["甲型", "120", "元"]) == "甲型120元"
    assert smart3w_document._join_ocr_words(["Use", "Python", "编程"]) == "Use Python编程"
    assert smart3w_document._join_ocr_words(["$4.", "50"]) == "$4.50"
    # 默认渲染取 Tesseract 推荐的 300 DPI；显式环境变量仍可覆盖。
    assert smart3w_document._ocr_render_dpi() == 300
    assert smart3w_document._reconstruct_ocr_layout("not\ta\tvalid\ttsv") is None
    assert smart3w_document._reconstruct_ocr_layout(TSV_HEADER + "\n") is None


# ----------------------------- 真实扫描 PDF（opt-in） -----------------------------

REAL_OCR_FONTS = {
    "eng": (
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ),
    "chi_sim": (
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simsun.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ),
}

REAL_OCR_PAGES = {
    "eng": {
        "lang": "eng",
        "title": "Quarterly Operations Review",
        "paragraphs": [
            [
                "Warehouse teams completed 1,248 shipments during the quarter.",
                "On-time delivery reached 96.4 percent across all regional depots.",
                "Managers reviewed staffing plans and expanded evening shifts.",
            ],
            [
                "Cold storage capacity remained stable throughout the summer.",
                "Inventory audits identified twelve low-stock items for replenishment.",
                "Supplier contracts were renewed with clearer delivery terms.",
            ],
        ],
        "table": [
            ["Item", "Quantity", "Unit Price"],
            ["Widget Alpha", "120", "$4.50"],
            ["Gadget Beta", "75", "$12.00"],
            ["Service Fee", "3", "$10.00"],
        ],
        "sizes": (57, 87),
        "column_lefts": (165, 1050, 1770),
    },
    "chi_sim": {
        "lang": "chi_sim",
        "title": "季度运营报告",
        "paragraphs": [
            [
                "本季度仓储团队共完成一千二百四十八批次发货。",
                "全国各区域仓库的准时交付率达到百分之九十六点四。",
                "管理人员复核了排班计划并增加了晚间值班班次。",
            ],
            [
                "冷藏库容量在整个夏季保持稳定。",
                "库存盘点发现十二种低库存商品需要及时补货。",
                "供应商合同已经续签并明确了交付条款。",
            ],
        ],
        "table": [
            ["物品", "数量", "单价"],
            ["甲型零件", "120", "4.50元"],
            ["乙型零件", "75", "12.00元"],
            ["配送服务", "3", "10.00元"],
        ],
        "sizes": (69, 96),
        "column_lefts": (165, 1050, 1770),
    },
}


def _real_ocr_font(candidates: tuple[str, ...]) -> Path | None:
    from PIL import ImageFont

    for candidate in candidates:
        path = Path(candidate)
        if not path.is_file():
            continue
        try:
            ImageFont.truetype(str(path), 32)
        except OSError:
            continue
        return path
    return None


def _write_real_scan_pdf(path: Path, case: dict[str, Any], font_path: Path) -> str:
    """在 300 DPI A4 上绘制清晰英文或中文扫描页（标题、双段正文、4x3 表格）。"""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 2480, 3508
    body_size, title_size = case["sizes"]
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    body = ImageFont.truetype(str(font_path), body_size)
    title = ImageFont.truetype(str(font_path), title_size)
    ground_truth: list[str] = []
    left = 165
    y = 150
    draw.text((left, y), case["title"], font=title, fill="black")
    ground_truth.append(case["title"])
    y += 150
    for paragraph in case["paragraphs"]:
        for line in paragraph:
            draw.text((left, y), line, font=body, fill="black")
            ground_truth.append(line)
            y += 90
        y += 68
    y += 18
    for row in case["table"]:
        for x, cell in zip(case["column_lefts"], row, strict=True):
            draw.text((int(x), y), cell, font=body, fill="black")
        ground_truth.append(" ".join(row))
        y += 112
    image.save(path, "PDF", resolution=300.0)
    return "\n".join(ground_truth)


def _markdown_table_rows(markdown: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped[1:-1].split("|")]
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        rows.append(cells)
    return rows


def _visible_ocr_text(markdown: str) -> str:
    parts: list[str] = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [cell.strip() for cell in stripped[1:-1].split("|")]
            if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
                continue
            parts.extend(cells)
        else:
            parts.append(stripped.replace("<br>", "\n"))
    return "\n".join(parts)


def _cer(ground_truth: str, prediction: str) -> tuple[float, int]:
    """忽略空白与 Unicode 兼容形式后的字符错误率（Levenshtein / GT 字符数）。"""
    import unicodedata

    def normalize(text: str) -> str:
        return "".join(unicodedata.normalize("NFKC", text).split())

    expected = normalize(ground_truth)
    actual = normalize(prediction)
    previous = list(range(len(actual) + 1))
    for i, expected_char in enumerate(expected, 1):
        current = [i]
        for j, actual_char in enumerate(actual, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[j] + 1,
                    previous[j - 1] + (expected_char != actual_char),
                )
            )
        previous = current
    distance = previous[-1]
    return (distance / len(expected) if expected else 0.0), distance


@pytest.mark.parametrize("case_name", ["eng", "chi_sim"])
def test_real_tesseract_scanned_pdf_recovers_text_and_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case_name: str
) -> None:
    """可选真机验证：SMART3W_TEST_REAL_OCR=1 + SMART3W_TEST_TESSERACT_CMD，可在 CI 跳过。"""
    if os.environ.get("SMART3W_TEST_REAL_OCR") != "1":
        pytest.skip("set SMART3W_TEST_REAL_OCR=1 and SMART3W_TEST_TESSERACT_CMD for real OCR")
    command = os.environ.get("SMART3W_TEST_TESSERACT_CMD", "").strip()
    if not command or not Path(command).is_file():
        pytest.skip("real tesseract executable is not configured/available")
    case = REAL_OCR_PAGES[case_name]
    font_path = _real_ocr_font(REAL_OCR_FONTS[case_name])
    if font_path is None:
        pytest.skip(f"no usable {case_name} font installed for raster scan generation")
    try:
        languages = subprocess.run(
            [command, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        pytest.skip(f"cannot query tesseract languages: {error}")
    installed = (languages.stdout + "\n" + languages.stderr).splitlines()
    if case["lang"] not in {line.strip() for line in installed}:
        pytest.skip(f"tesseract language {case['lang']} is not installed")

    scan = tmp_path / f"real-{case_name}.pdf"
    truth = _write_real_scan_pdf(scan, case, font_path)
    monkeypatch.setenv("SMART3W_TESSERACT_CMD", command)
    monkeypatch.setenv("SMART3W_OCR_LANG", case["lang"])

    result = extract_document_file(scan)
    markdown = result["markdown"]

    assert result["ocr_attempted"] == 1
    assert result["ocr_pages"] == 1
    assert result["ocr_failed"] == 0
    assert result["ocr_layout_attempted"] == 1
    assert result["ocr_layout_pages"] == 1
    assert result["ocr_layout_failed"] == 0
    assert result["ocr_layout_tables"] == 1
    assert result["ocr_layout_table_rows"] == 4
    assert result["ocr_layout_table_columns"] == 3
    assert result["ocr_layout_paragraphs"] >= 2
    assert result["ocr_layout_lines"] >= 10

    table_rows = _markdown_table_rows(markdown)
    assert len(table_rows) == 4
    assert all(len(row) == 3 for row in table_rows)
    assert table_rows[0] == case["table"][0]
    assert _visible_ocr_text(markdown).splitlines()
    assert case["title"] in _visible_ocr_text(markdown)

    cer, distance = _cer(truth, _visible_ocr_text(markdown))
    assert cer <= 0.02, f"{case_name} CER {cer:.4f} ({distance} edits)\n{markdown}"
    # 真实 300 DPI 下数字/货币被正确附着，不把拆词空格带进 Markdown 表格。
    assert "4.50元" in markdown if case_name == "chi_sim" else "$4.50" in markdown


def _append_revision(paragraph: Any, tag: str, text: str, *, deleted: bool, revision_id: int) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    revision = OxmlElement("w:" + tag)
    revision.set(qn("w:id"), str(revision_id))
    revision.set(qn("w:author"), "Regression Tester")
    run = OxmlElement("w:r")
    text_el = OxmlElement("w:delText" if deleted else "w:t")
    text_el.set(XML_SPACE, "preserve")
    text_el.text = text
    run.append(text_el)
    revision.append(run)
    paragraph._p.append(revision)


def test_docx_revisions_preserve_deleted_and_moved_text(tmp_path: Path) -> None:
    from docx import Document

    document = Document()
    first = document.add_paragraph("Visible ")
    _append_revision(first, "del", "removed text", deleted=True, revision_id=101)
    first.add_run(" after")

    second = document.add_paragraph()
    _append_revision(second, "moveFrom", "relocated from", deleted=True, revision_id=102)
    second.add_run(" and ")
    _append_revision(second, "moveTo", "relocated to", deleted=False, revision_id=103)

    third = document.add_paragraph()
    _append_revision(third, "ins", "inserted only", deleted=False, revision_id=104)

    docx_path = tmp_path / "revisions.docx"
    document.save(docx_path)

    result = extract_document_file(docx_path)

    assert result["markdown"].split("\n\n") == [
        "Visible ~~removed text~~ after",
        "~~relocated from~~ and relocated to",
        "inserted only",
    ]
    assert result["revisions"] == 4
    assert result["deleted_chars"] == len("removed text") + len("relocated from")
    assert result["deleted_chars"] == 26
    assert result["nested_tables"] == 0


def _set_cell_text(cell: Any, text: str) -> None:
    cell.text = ""
    cell.paragraphs[0].add_run(text)


def test_docx_nested_tables_render_inside_cells_and_count_depths(tmp_path: Path) -> None:
    from docx import Document

    document = Document()
    outer = document.add_table(rows=2, cols=2)
    _set_cell_text(outer.cell(0, 0), "Name")
    _set_cell_text(outer.cell(0, 1), "Detail")
    _set_cell_text(outer.cell(1, 0), "Widget")
    _set_cell_text(outer.cell(1, 1), "Summary")

    inner = outer.cell(1, 1).add_table(rows=2, cols=2)
    _set_cell_text(inner.cell(0, 0), "Metric")
    _set_cell_text(inner.cell(0, 1), "Value")
    _set_cell_text(inner.cell(1, 0), "Latency")
    _set_cell_text(inner.cell(1, 1), "12 ms")

    deep = inner.cell(1, 1).add_table(rows=2, cols=2)
    _set_cell_text(deep.cell(0, 0), "DeepKey")
    _set_cell_text(deep.cell(0, 1), "DeepVal")
    _set_cell_text(deep.cell(1, 0), "Leaf")
    _set_cell_text(deep.cell(1, 1), "ok")

    docx_path = tmp_path / "nested-tables.docx"
    document.save(docx_path)

    result = extract_document_file(docx_path)
    markdown = result["markdown"]

    assert result["tables"] == 1
    assert result["nested_tables"] == 2
    # 外层表格仍是 3 行 Markdown：嵌套内容用 <br> 内联而不是截断/拆毁外层表格。
    assert len(markdown.splitlines()) == 3
    assert markdown.splitlines()[0] == "| Name | Detail |"
    assert markdown.splitlines()[1] == "| --- | --- |"
    outer_row = markdown.splitlines()[2]
    assert outer_row.startswith("| Widget | ")
    assert "Summary<br>" in outer_row
    assert "Metric" in outer_row and "Value" in outer_row and "Latency" in outer_row
    assert "DeepKey" in outer_row and "DeepVal" in outer_row and "Leaf" in outer_row and "ok" in outer_row
    assert outer_row.count("<br>") >= 6
    # 嵌套表的分隔符在父表内只保留一层转义，避免内容被静默丢弃。
    assert "\\| Metric \\|" in outer_row
    assert "DeepKey" in outer_row and "\x5c\x5c| DeepKey" not in outer_row
    assert result["revisions"] == 0
    assert result["deleted_chars"] == 0


def _read_zip(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _write_zip(path: Path, members: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def _comment_ref(paragraph: Any, comment_id: int) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run("needs input")
    start = OxmlElement("w:commentRangeStart")
    start.set(qn("w:id"), str(comment_id))
    run._r.addprevious(start)
    end = OxmlElement("w:commentRangeEnd")
    end.set(qn("w:id"), str(comment_id))
    run._r.addnext(end)
    ref_run = OxmlElement("w:r")
    reference = OxmlElement("w:commentReference")
    reference.set(qn("w:id"), str(comment_id))
    ref_run.append(reference)
    paragraph._p.append(ref_run)


def _footnote_and_endnote_refs(paragraph: Any, footnote_id: int, endnote_id: int) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run(" notes")
    footnote = OxmlElement("w:footnoteReference")
    footnote.set(qn("w:id"), str(footnote_id))
    run._r.append(footnote)
    endnote = OxmlElement("w:endnoteReference")
    endnote.set(qn("w:id"), str(endnote_id))
    run._r.append(endnote)


def _write_custom_annotation_package(path: Path) -> None:
    from docx import Document

    document = Document()
    _comment_ref(document.add_paragraph("Reviewed claim "), 21)
    _footnote_and_endnote_refs(document.add_paragraph("References:"), 7, 9)
    document.save(path)

    members = _read_zip(path)
    rels_name = "word/_rels/document.xml.rels"
    rels_root = ET.fromstring(members[rels_name])
    custom_rels = [
        (
            "rIdCommentsCustom",
            "notes/custom-comments.xml",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments",
        ),
        (
            "rIdFootnotesCustom",
            "../custom/notes/footnotes-alt.xml",
            "http://purl.oclc.org/ooxml/officeDocument/relationships/footnotes",
        ),
        (
            "rIdEndnotesCustom",
            "annotations/../notes/endnotes-custom.xml",
            "http://purl.oclc.org/ooxml/officeDocument/relationships/endnotes",
        ),
    ]
    for rel_id, target, rel_type in custom_rels:
        relationship = ET.SubElement(rels_root, "{" + PKG_REL_NS + "}Relationship")
        relationship.set("Id", rel_id)
        relationship.set("Type", rel_type)
        relationship.set("Target", target)
    members[rels_name] = ET.tostring(rels_root, encoding="utf-8", xml_declaration=True)

    members["word/notes/custom-comments.xml"] = (
        '<w:comments xmlns:w="' + W_NS + '">'
        '<w:comment w:id="21" w:author="Custom Reviewer" w:initials="CR">'
        "<w:p><w:r><w:t>Comment from custom relationship path.</w:t></w:r></w:p>"
        "</w:comment></w:comments>"
    ).encode("utf-8")
    members["custom/notes/footnotes-alt.xml"] = (
        '<w:footnotes xmlns:w="' + W_NS + '">'
        '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        '<w:footnote w:id="7"><w:p><w:r><w:t>Footnote from custom relative target.</w:t></w:r></w:p></w:footnote>'
        "</w:footnotes>"
    ).encode("utf-8")
    members["word/notes/endnotes-custom.xml"] = (
        '<w:endnotes xmlns:w="' + W_NS + '">'
        '<w:endnote w:id="9"><w:p><w:r><w:t>Endnote after normalized relative target.</w:t></w:r></w:p></w:endnote>'
        "</w:endnotes>"
    ).encode("utf-8")

    content_types_name = "[Content_Types].xml"
    types_root = ET.fromstring(members[content_types_name])
    overrides = {
        "comments": (
            "/word/notes/custom-comments.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml",
        ),
        "footnotes": (
            "/custom/notes/footnotes-alt.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml",
        ),
        "endnotes": (
            "/word/notes/endnotes-custom.xml",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.endnotes+xml",
        ),
    }
    for part_name, content_type in overrides.values():
        override = ET.SubElement(types_root, "{" + CT_NS + "}Override")
        override.set("PartName", part_name)
        override.set("ContentType", content_type)
    members[content_types_name] = ET.tostring(types_root, encoding="utf-8", xml_declaration=True)
    _write_zip(path, members)


def test_docx_annotation_parts_follow_relationship_targets(tmp_path: Path) -> None:
    path = tmp_path / "custom-annotations.docx"
    _write_custom_annotation_package(path)

    result = extract_document_file(path)
    markdown = result["markdown"]

    assert "Reviewed claim needs input[^comment21]" in markdown
    assert "References: notes[^fn7][^en9]" in markdown
    assert "[^comment21]: Comment from custom relationship path." in markdown
    assert "[^fn7]: Footnote from custom relative target." in markdown
    assert "[^en9]: Endnote after normalized relative target." in markdown


def test_docx_annotation_relationships_reject_escape_external_and_prefer_custom(tmp_path: Path) -> None:
    path = tmp_path / "hostile-annotations.docx"
    rels_root = ET.Element("{" + PKG_REL_NS + "}Relationships")
    specs = [
        (
            "c1",
            "../../outside-comments.xml",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments",
            None,
        ),
        (
            "f1",
            "https://example.invalid/footnotes.xml",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes",
            "External",
        ),
        (
            "e1",
            "../word/./annotations/../annotations/endnotes.xml",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/endnotes",
            None,
        ),
    ]
    for rel_id, target, rel_type, mode in specs:
        relationship = ET.SubElement(rels_root, "{" + PKG_REL_NS + "}Relationship")
        relationship.set("Id", rel_id)
        relationship.set("Type", rel_type)
        relationship.set("Target", target)
        if mode:
            relationship.set("TargetMode", mode)
    members = {
        "word/_rels/document.xml.rels": ET.tostring(rels_root, encoding="utf-8", xml_declaration=True),
        "word/comments.xml": (
            '<w:comments xmlns:w="' + W_NS + '">'
            '<w:comment w:id="1" w:author="Safe Author"><w:p><w:r><w:t>Safe standard comment</w:t></w:r></w:p></w:comment>'
            "</w:comments>"
        ).encode("utf-8"),
        "outside-comments.xml": (
            '<w:comments xmlns:w="' + W_NS + '">'
            '<w:comment w:id="99" w:author="Outside"><w:p><w:r><w:t>Must never be read</w:t></w:r></w:p></w:comment>'
            "</w:comments>"
        ).encode("utf-8"),
        "word/endnotes.xml": (
            '<w:endnotes xmlns:w="' + W_NS + '">'
            '<w:endnote w:id="8"><w:p><w:r><w:t>Default endnote should lose</w:t></w:r></w:p></w:endnote>'
            "</w:endnotes>"
        ).encode("utf-8"),
        "word/annotations/endnotes.xml": (
            '<w:endnotes xmlns:w="' + W_NS + '">'
            '<w:endnote w:id="9"><w:p><w:r><w:t>Normalized endnote</w:t></w:r></w:p></w:endnote>'
            "</w:endnotes>"
        ).encode("utf-8"),
    }
    _write_zip(path, members)

    annotations = smart3w_document._load_docx_annotations(path)

    assert annotations["comments"] == {"1": ("Safe Author", "Safe standard comment")}
    assert annotations["footnotes"] == {}
    assert annotations["endnotes"] == {"9": "Normalized endnote"}


def _dockerfile_instructions() -> list[str]:
    instructions: list[str] = []
    current = ""
    for raw_line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        instructions.append((current + line).strip())
        current = ""
    if current:
        instructions.append(current.strip())
    return instructions


def test_dockerfile_runtime_installs_real_tesseract_languages_and_stays_non_root() -> None:
    instructions = _dockerfile_instructions()
    from_indexes = [index for index, line in enumerate(instructions) if line.upper().startswith("FROM ")]
    assert from_indexes
    runtime = instructions[from_indexes[-1] + 1 :]

    apt_runs = [line for line in runtime if line.startswith("RUN ") and "apt-get install" in line]
    assert apt_runs, "runtime stage must install OCR packages with apt-get"
    matching = [
        run
        for run in apt_runs
        if all(pkg in run for pkg in ("tesseract-ocr", "tesseract-ocr-eng", "tesseract-ocr-chi-sim"))
    ]
    assert matching, "runtime image must include tesseract binary plus eng and chi_sim traineddata"
    assert any("--no-install-recommends" in run for run in matching)
    assert any("rm -rf /var/lib/apt/lists/*" in run for run in matching)
    users = [line for line in runtime if line.upper().startswith("USER ")]
    assert users, "runtime stage must declare a non-root USER"
    assert users[-1] == "USER smart3w"
    assert not any(user.upper() in ("USER ROOT", "USER 0") for user in users)
