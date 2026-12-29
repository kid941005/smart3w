"""Rust 加速后端测试。

二进制未构建（rust/target/release/smart3w-rs）时整组跳过；构建后覆盖
html2md / pdf2md / xlsx2md / csv2md / doctor 以及 off 模式回退。
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import smart3w_rust  # noqa: E402

FIXTURE_PDF = Path(__file__).resolve().parent / "fixtures" / "sample.pdf"

pytestmark = pytest.mark.skipif(
    not smart3w_rust.available(), reason="smart3w-rs 二进制未构建（cargo build --release）"
)


def test_doctor_reports_ok():
    info = smart3w_rust.doctor()
    assert info["available"] is True
    assert info["path"]
    assert info["info"] and info["info"].get("ok") is True


def test_html_to_markdown_basic():
    html = (
        "<html><head><title>Demo</title></head><body><article>"
        "<h1>Hello</h1><p>World <a href=\"https://example.com\">link</a></p>"
        "<ul><li>a</li><li>b</li></ul></article></body></html>"
    )
    md = smart3w_rust.html_to_markdown(html)
    assert md
    assert "Hello" in md
    assert "World" in md
    assert "https://example.com" in md


def test_html_empty_returns_none():
    assert smart3w_rust.html_to_markdown("   ") is None


def test_html_to_markdown_omits_nonvisible_nodes():
    html = (
        "<html><head><title>Visibility Notes</title><script>window.SCRIPTLEAK = 1;</script></head><body>"
        "<main><article><h1>Visible heading</h1><p>Visible body copy.</p>"
        '<p style="display: none">HIDDENINLINELEAK</p>'
        '<div style="visibility: hidden"><p>NESTEDHIDDENLEAK</p></div>'
        "<p hidden>HIDDENATTRIBUTELEAK</p><p inert>INERTLEAK</p>"
        '<div aria-hidden="true"><p>ARIAHIDDENLEAK</p></div>'
        "<p>Second visible paragraph.</p></article></main></body></html>"
    )
    md = smart3w_rust.html_to_markdown(html)
    assert md
    # html2md 会转义下划线；先还原再检查，避免漏掉被反斜杠掩盖的隐藏文字
    unescaped = md.replace("\\_", "_")
    assert "Visible heading" in md and "Second visible paragraph." in md
    for marker in (
        "HIDDENINLINELEAK",
        "NESTEDHIDDENLEAK",
        "HIDDENATTRIBUTELEAK",
        "INERTLEAK",
        "ARIAHIDDENLEAK",
        "SCRIPTLEAK",
    ):
        assert marker not in unescaped, f"{marker} leaked: {unescaped}"


def test_pdf_to_markdown_fixture():
    result = smart3w_rust.pdf_to_markdown(FIXTURE_PDF.read_bytes())
    assert result is not None
    markdown, pages = result
    assert "Hello PDF" in markdown
    assert pages == 1


def test_html_to_markdown_omits_stylesheet_hidden_elements():
    """P2-18：<style> 中 display:none/visibility:hidden 命中的元素不能进入 Markdown。"""
    html = (
        "<html><head><title>CSS Visibility</title><style>"
        ".secret { display: none; }"
        "#ad { visibility: hidden !important; }"
        "article .nested { display:none; }"
        "@media print { .print-visible { display:none } }"
        "</style></head><body><main><article><h1>Visible heading</h1>"
        "<p>Visible body copy.</p>"
        '<div class="secret"><p>CSSCLASSLEAK</p></div>'
        '<div id="ad"><p>CSSIDLEAK</p></div>'
        '<section><span class="nested">CSSDESCENDANTLEAK</span></section>'
        '<p class="print-visible">PRINTVISIBLE</p>'
        "</article></main></body></html>"
    )
    md = smart3w_rust.html_to_markdown(html)
    assert md
    assert "Visible heading" in md and "Visible body copy." in md
    assert "PRINTVISIBLE" in md
    for marker in ("CSSCLASSLEAK", "CSSIDLEAK", "CSSDESCENDANTLEAK"):
        assert marker not in md, f"{marker} leaked: {md}"


def test_xlsx_to_markdown(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    path = tmp_path / "sample.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["Name", "Value"])
    sheet.append(["alpha", 42])
    workbook.save(str(path))
    result = smart3w_rust.xlsx_to_markdown(path.read_bytes())
    assert result is not None
    markdown, sheets = result
    assert sheets == ["Data"]
    assert "## Data" in markdown
    assert "| Name | Value |" in markdown
    assert "| alpha | 42 |" in markdown


def test_xlsx_sparse_cells_rejected_before_dense_allocation(tmp_path):
    """伪造的 dimension 声明不能绕过表格上限，稀疏远端单元格不应触发稠密分配。"""
    openpyxl = pytest.importorskip("openpyxl")
    path = tmp_path / "sparse.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet["A1"] = "near"
    sheet["XFD800"] = "far"
    workbook.save(str(path))

    raw = path.read_bytes()
    patched = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as source, zipfile.ZipFile(patched, "w") as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                text = data.decode("utf-8")
                start = text.index('<dimension ref="')
                end = text.index('"', start + len('<dimension ref="'))
                data = (text[:start] + '<dimension ref="A1:A1"' + text[end + 1:]).encode("utf-8")
            target.writestr(info, data)

    exe = smart3w_rust.binary_path()
    proc = subprocess.run(
        [str(exe), "xlsx2md"], input=patched.getvalue(), capture_output=True, timeout=15
    )
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error"].startswith("xlsx table too large:"), payload
    assert "(800 rows x 16384 cols)" in payload["error"], payload


def test_csv_to_markdown():
    result = smart3w_rust.csv_to_markdown(b"Name,Value\nalpha,42\n")
    assert result is not None
    markdown, rows = result
    assert "| Name | Value |" in markdown
    assert "| alpha | 42 |" in markdown
    assert rows == 1


def test_off_mode_disables_backend(monkeypatch):
    monkeypatch.setenv("SMART3W_RUST", "off")
    smart3w_rust._BINARY_CACHE.clear()
    try:
        assert smart3w_rust.available() is False
        assert smart3w_rust.html_to_markdown("<p>x</p>") is None
    finally:
        monkeypatch.delenv("SMART3W_RUST", raising=False)
        smart3w_rust._BINARY_CACHE.clear()
